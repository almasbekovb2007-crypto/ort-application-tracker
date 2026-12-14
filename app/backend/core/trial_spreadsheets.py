from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.datavalidation import DataValidation
from rest_framework.exceptions import ValidationError

from . import services
from .errors import Conflict
from .models import TRIAL_GENERAL_SECTIONS, TrialRegistration, TrialTest


SHEET = 'Результаты'
HEADER = 6
MAX_UPLOAD_SIZE = 900_000
SIGNER = signing.Signer(salt='bagyt.trial-results.v1')
GENERAL_HEADERS = ('Математика', 'Аналогии', 'Чтение и понимание', 'Грамматика')
XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _headers(trial):
    scores = (*GENERAL_HEADERS, 'Общий балл') if trial.result_format == 'general' else ('Балл',)
    return ('Имя участника', *scores, 'Рекомендации', 'Код строки')


def _participants(trial):
    return trial.registrations.filter(status__in=TrialRegistration.CONFIRMED_STATUSES)


def _row_identity(trial, registration):
    return [trial.pk, trial.result_format, trial.subject, registration.pk]


def _revision(registration):
    return registration.attendance_confirmed_at.isoformat() if registration.attendance_confirmed_at else None


def _literal(cell, text):
    cell.value = text
    cell.data_type = 's'


def export_results(user, trial_id):
    center = services.own_center(user)
    trial = get_object_or_404(TrialTest, pk=trial_id, center=center)
    participants = list(_participants(trial).order_by('contact_name', 'pk'))
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = SHEET
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = 'C7'
    sheet.column_dimensions['A'].width = 2
    workbook.calculation.calcMode = 'autoNoTable'
    workbook.calculation.iterate = True
    workbook.calculation.iterateCount = 100
    workbook.calculation.iterateDelta = 0.001
    general = trial.result_format == 'general'
    headers = _headers(trial)
    last_column = len(headers) + 1
    end = get_column_letter(last_column)
    sheet.column_dimensions[end].hidden = True
    sheet['A2'] = 'x'
    sheet['A2'].font = Font(name='Helvetica Neue', size=10, color='A4AA9E')
    _literal(sheet['B2'], f'Баллы участников: {trial.title}')
    sheet['B2'].font = Font(name='Helvetica Neue', size=14, bold=True, color='17352E')
    sheet['B3'] = SHEET
    sheet['B3'].font = Font(name='Helvetica Neue', size=10, color='53675E')
    sheet['B5'] = 'Пустые баллы у участника без результата означают «Не пришёл».'
    sheet['B5'].font = Font(name='Helvetica Neue', size=10, italic=True, color='53675E')
    for column in range(2, last_column):
        sheet.cell(2, column).border = Border(bottom=Side(style='thin', color='9BBCAB'))
    widths = (33, 14, 14, 22, 14, 15, 54) if general else (33, 14, 54)
    for column, width in enumerate(widths, 2):
        sheet.column_dimensions[get_column_letter(column)].width = width
    for column, label in enumerate(headers, 2):
        cell = sheet.cell(HEADER, column, label)
        cell.font = Font(name='Helvetica Neue', size=10, bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='146B59')
        cell.alignment = Alignment(horizontal='center', vertical='center')
    sheet.row_dimensions[HEADER].height = 18
    for row, registration in enumerate(participants, HEADER + 1):
        sheet.row_dimensions[row].height = 14
        _literal(sheet.cell(row, 2), registration.contact_name)
        published = registration.result_published_at
        scores = ([registration.section_scores.get(key) for key in TRIAL_GENERAL_SECTIONS]
                  if general else [registration.score])
        if published:
            for column, score in enumerate(scores, 3):
                sheet.cell(row, column, score)
        if general:
            sheet.cell(row, 7, f'=IF(COUNT(C{row}:F{row})=4,SUM(C{row}:F{row}),"")')
        _literal(sheet.cell(row, last_column - 1), registration.result_feedback if published else '')
        _literal(sheet.cell(row, last_column), SIGNER.sign_object([*_row_identity(trial, registration), _revision(registration)]))
        for column in range(2, last_column):
            cell = sheet.cell(row, column)
            cell.font = Font(name='Helvetica Neue', size=10, color='17352E')
            cell.alignment = Alignment(wrap_text=True, vertical='center')
            if column in (2, last_column - 1):
                cell.number_format = '@'
            if column in range(3, 7 if general else 4) or column == last_column - 1:
                cell.fill = PatternFill('solid', fgColor='FFF3D5')
        if len(registration.contact_name) > 33 or published and len(registration.result_feedback) > 50:
            sheet.row_dimensions[row].height = 28
    if participants:
        last_row = HEADER + len(participants)
        sheet.auto_filter.ref = f'B{HEADER}:{end}{last_row}'
        validation = DataValidation(type='whole', operator='between', formula1=0, formula2=1000,
                                    allow_blank=True, showErrorMessage=True)
        validation.error = 'Введите целое число от 0 до 1000.'
        sheet.add_data_validation(validation)
        validation.add(f'C{HEADER + 1}:{"F" if general else "C"}{last_row}')
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def _score(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,4}', value.strip()):
        value = int(value.strip())
    if type(value) is float and value.is_integer():
        value = int(value)
    if type(value) is not int or not 0 <= value <= 1000:
        raise ValueError('Баллы должны быть целыми числами от 0 до 1000.')
    return value


def _read_rows(upload, trial, expected_rows):
    if not upload.name.lower().endswith('.xlsx') or upload.size > MAX_UPLOAD_SIZE:
        raise ValidationError('Загрузите файл Excel (.xlsx) размером до 900 КБ.')
    workbook = None
    try:
        with ZipFile(upload) as package:
            files = package.infolist()
            if len(files) > 100 or sum(file.file_size for file in files) > 12 * 1024 * 1024:
                raise ValidationError('Размер содержимого файла превышает допустимый.')
        upload.seek(0)
        workbook = load_workbook(upload, read_only=True, data_only=False, keep_links=False)
        if SHEET not in workbook.sheetnames:
            raise ValidationError('Загрузите заполненный файл, скачанный из этого теста.')
        sheet = workbook[SHEET]
        sheet.reset_dimensions()
        rows = iter(sheet.iter_rows(min_row=HEADER, min_col=2, max_col=len(_headers(trial)) + 1,
                                    max_row=HEADER + expected_rows + 20))
        if tuple(cell.value for cell in next(rows, ())) != _headers(trial):
            raise ValidationError('Столбцы изменились. Скачайте новый файл для этого теста.')
        return [(index, cells) for index, cells in enumerate(rows, HEADER + 1)
                if any(cell.value is not None for cell in cells)]
    except (BadZipFile, InvalidFileException, SyntaxError, DefusedXmlException, OSError,
            KeyError, ValueError, TypeError, RuntimeError):
        raise ValidationError('Не удалось прочитать файл Excel. Скачайте новый шаблон и сохраните его в формате .xlsx.')
    finally:
        if workbook:
            workbook.close()


def _row_update(trial, registration, cells):
    general = trial.result_format == 'general'
    score_cells = cells[1:5] if general else cells[1:2]
    feedback_cell = cells[-2]
    if any(cell.data_type in ('f', 'e') for cell in (*score_cells, feedback_cell)):
        raise ValueError('В полях баллов и рекомендаций вводите значения.')
    scores = [_score(cell.value) for cell in score_cells]
    feedback = feedback_cell.value if feedback_cell.value is not None else ''
    if not isinstance(feedback, str) or len(feedback) > 3000:
        raise ValueError('Рекомендации должны быть текстом до 3000 символов.')
    feedback = feedback.strip()
    if all(score is None for score in scores):
        if registration.result_published_at:
            return None
        if feedback:
            raise ValueError('Заполните баллы, если хотите опубликовать рекомендации.')
        return None if registration.confirmed_status == 'missed' else {'outcome': 'missed'}
    if any(score is None for score in scores):
        raise ValueError('Заполните все четыре балла общего теста или оставьте их все пустыми.')
    result = {'section_scores': dict(zip(TRIAL_GENERAL_SECTIONS, scores))} if general else {'score': scores[0]}
    old = {'section_scores': registration.section_scores} if general else {'score': registration.score}
    if registration.result_published_at and result == old and feedback == registration.result_feedback:
        return None
    return {'outcome': 'publish', 'feedback': feedback, **result}


@transaction.atomic
def import_results(user, trial_id, upload):
    center = services.own_center(user)
    trial = get_object_or_404(TrialTest.objects.select_for_update(), pk=trial_id, center=center)
    now = timezone.now()
    if now < trial.ends_at:
        raise Conflict('Загрузить результаты можно после окончания теста.')
    roster = {r.pk: r for r in _participants(trial).select_for_update().order_by('pk')}
    if not roster:
        raise Conflict('В этом тесте нет подтверждённых участников.')
    rows = _read_rows(upload, trial, len(roster))
    seen = set()
    updated = []
    counts = {'published': 0, 'missed': 0, 'unchanged': 0}
    for row, cells in rows:
        try:
            token = SIGNER.unsign_object(cells[-1].value or '')
            if not isinstance(token, list) or len(token) != 5 or type(token[3]) is not int:
                raise signing.BadSignature
            registration = roster.get(token[3])
            if (not registration or token[:4] != _row_identity(trial, registration)
                    or cells[0].value != registration.contact_name or registration.pk in seen):
                raise ValueError('Участник не совпадает со списком теста. Скачайте новый файл.')
            seen.add(registration.pk)
            update = _row_update(trial, registration, cells)
            if update is None:
                counts['unchanged'] += 1
                continue
            if token[4] != _revision(registration):
                raise ValueError('Запись изменилась после скачивания. Скачайте новый файл.')
            services.apply_trial_outcome(trial, registration, update, now, allow_mark_present=True)
            updated.append(registration)
            counts['published' if update['outcome'] == 'publish' else 'missed'] += 1
        except (signing.BadSignature, TypeError, AttributeError):
            raise ValidationError(f'Строка {row}: код участника не совпадает с шаблоном.')
        except ValueError as error:
            raise ValidationError(f'Строка {row}: {error}')
    if seen != roster.keys():
        raise ValidationError('Список участников изменился или в файле удалены строки. Скачайте новый файл.')
    TrialRegistration.objects.bulk_update(updated, services.TRIAL_OUTCOME_FIELDS)
    if updated:
        services.audit(user, 'trial_results_imported', trial_id=trial.pk, **counts)
    return counts
