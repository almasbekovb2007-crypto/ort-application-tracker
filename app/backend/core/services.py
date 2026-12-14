import logging
import re
from uuid import uuid4
from datetime import time
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.core.mail import send_mail
from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import format_html
from rest_framework.exceptions import PermissionDenied, ValidationError
from .billing import course_checkout_active
from .errors import Conflict
from .models import (Application, AuditLog, Category, Center, CenterFavorite, Cohort, Course, CourseFavorite, Discount, Payment, TRIAL_GENERAL_SECTIONS,
    Language, Notification, Review, Schedule, Teacher, TrialRegistration, TrialTest)


def require_role(user, role):
    if not user.is_authenticated or user.is_blocked:
        raise PermissionDenied('Недостаточно прав для этого действия.')
    active_role = getattr(user, '_workspace_role', user.role.name) if user.role.name == 'admin' else user.role.name
    if active_role != role:
        raise PermissionDenied('Недостаточно прав для этого действия.')


def own_center(user, approved=False):
    require_role(user, 'center')
    center = get_object_or_404(Center, owner=user)
    if approved and center.verification_status != 'approved': raise PermissionDenied('Дождитесь проверки центра администратором.')
    return center


def audit(user, action, **details):
    AuditLog.objects.create(user=user if user.is_authenticated else None, action=action, details=details)


def notify(user, title, message, link=''):
    message = message[:1000]
    link = link[:500]
    Notification.objects.create(user=user, title=title, message=message, link=link)
    url = f'{settings.APP_BASE_URL}/#{link}' if link.startswith('/') else ''
    transaction.on_commit(lambda: _email_notification(user, title, message, url))


def _email_notification(user, title, message, url):
    body = f'{message}\n\nОткрыть в Багыт: {url}' if url else message
    action = format_html(
        '<p style="margin:24px 0 0"><a href="{}" style="display:inline-block;padding:12px 18px;'
        'border-radius:8px;background:#146b59;color:#fff;text-decoration:none">Открыть в Багыт</a></p>', url
    ) if url else ''
    html = format_html(
        '<div lang="ru" style="background:#f3f6ef;padding:20px 12px;font:16px/1.55 Arial,sans-serif;color:#17352e">'
        '<div style="max-width:560px;margin:auto;background:#fff;border:1px solid #dce3d8;border-radius:14px">'
        '<div style="padding:16px 24px;background:#146b59;color:#fff;font-size:22px;font-weight:bold">Багыт</div>'
        '<div style="padding:24px"><h1 style="font-size:22px;line-height:1.3;margin:0 0 12px">{}</h1>'
        '<p style="margin:0;white-space:pre-line">{}</p>{}</div>'
        '<div style="padding:12px 24px;border-top:1px solid #dce3d8;color:#54665d;font-size:13px">'
        'Багыт · Подготовка к ОРТ в Кыргызстане</div></div></div>', title, message, action
    )
    try:
        return send_mail(f'Багыт — {title}', body, settings.DEFAULT_FROM_EMAIL,
            [user.email], html_message=html, fail_silently=False) == 1
    except Exception as error:
        # Keep the in-app notification even when SMTP is temporarily unavailable.
        logging.getLogger('core.notifications').warning('Could not email notification to user %s (%s)', user.pk, type(error).__name__)
        return False


@transaction.atomic
def set_favorite(user, kind, object_id, saved):
    require_role(user, 'student')
    if kind == 'course':
        target = get_object_or_404(Course, pk=object_id, moderation_status='approved', center__verification_status='approved')
        model, field = CourseFavorite, 'course'
    elif kind == 'center':
        target = get_object_or_404(Center, pk=object_id, verification_status='approved')
        model, field = CenterFavorite, 'center'
    else:
        raise ValidationError({'kind': ['Неизвестный тип избранного.']})
    query = {field: target}
    if saved:
        model.objects.get_or_create(user=user, **query)
    else:
        model.objects.filter(user=user, **query).delete()
    audit(user, 'favorite_' + ('saved' if saved else 'removed'), kind=kind, object_id=target.pk)
    return target


def notify_favoriters(cohort):
    if not public_cohort(cohort):
        return
    course = cohort.course
    favorite_ids = set(CourseFavorite.objects.filter(course=course).values_list('user_id', flat=True))
    favorite_ids.update(CenterFavorite.objects.filter(center=cohort.center).values_list('user_id', flat=True))
    if not favorite_ids:
        return
    from .models import User
    recipients = User.objects.filter(pk__in=favorite_ids, role__name='student', is_blocked=False)
    for recipient in recipients:
        link = f'/course/{course.pk}?cohort={cohort.pk}'
        if not Notification.objects.filter(user=recipient, title='Новый поток в избранном', link=link).exists():
            notify(recipient, 'Новый поток в избранном',
                f'У курса «{course.title}» в центре «{cohort.center.name}» появился поток «{cohort.name}». Начало занятий: {cohort.start_date:%d.%m.%Y}.',
                link=link)


def public_cohort(cohort):
    return cohort.course.moderation_status == 'approved' and cohort.center.verification_status == 'approved'


def final_price(cohort):
    today = timezone.localdate()
    discounts = [d for d in cohort.discounts.all() if d.valid_from <= today <= d.valid_until]
    discount = max((d.percent for d in discounts), default=Decimal('0'))
    return (cohort.price * (1 - discount / Decimal('100'))).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


def booking_amount(cohort, course_price):
    if cohort.booking_fee_mode == 'percent':
        amount = (course_price * cohort.booking_fee / Decimal('100')).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    else:
        amount = cohort.booking_fee
    return min(course_price, amount)


def accepted_count(cohort):
    return Application.objects.filter(cohort=cohort, status='accepted').count()


@transaction.atomic
def apply_to_cohort(user, data):
    require_role(user, 'student')
    cohort = get_object_or_404(Cohort.objects.select_for_update(of=('self',)).select_related('course', 'center__owner'), pk=data['cohort_id'])
    if not public_cohort(cohort) or cohort.status != 'open' or cohort.end_date < timezone.localdate(): raise Conflict('Набор в этот поток закрыт.')
    if accepted_count(cohort) >= cohort.capacity: raise Conflict('В потоке больше нет свободных мест.')
    existing = Application.objects.filter(student=user, cohort=cohort).first()
    if existing and existing.status in ['pending', 'accepted']: return existing, False
    if existing and existing.status == 'rejected': raise Conflict('Заявка отклонена. Свяжитесь с центром для повторной записи.')
    price = final_price(cohort)
    values = dict(contact_name=data['name'], contact_phone=data['phone'], comment=data['comment'], status='pending',
        price_snapshot=price, booking_fee_snapshot=booking_amount(cohort, price), decision_reason='')
    if existing:
        for key, value in values.items(): setattr(existing, key, value)
        existing.created_at = timezone.now(); existing.save(); application = existing
    else: application = Application.objects.create(student=user, cohort=cohort, **values)
    audit(user, 'application_created', application_id=application.id, cohort_id=cohort.id)
    notify(cohort.center.owner, 'Новая заявка', f'{data["name"]}: {cohort.course.title}, {cohort.name}.')
    return application, True


@transaction.atomic
def decide_application(user, application_id, status, reason=''):
    center = own_center(user, approved=True)
    initial = get_object_or_404(Application.objects.filter(cohort__center=center), pk=application_id)
    cohort = Cohort.objects.select_for_update().get(pk=initial.cohort_id)
    application = Application.objects.select_for_update().get(pk=application_id)
    if application.status == status: return application
    if application.status != 'pending': raise Conflict('Заявка уже обработана. Обновите страницу.')
    if status == 'accepted':
        if cohort.status != 'open' or not public_cohort(cohort): raise Conflict('Набор в поток закрыт.')
        if accepted_count(cohort) >= cohort.capacity: raise Conflict('Свободных мест больше нет.')
    elif status != 'rejected': raise ValidationError('Недопустимый статус.')
    application.status = status; application.decision_reason = reason[:1000]; application.save()
    if status == 'accepted' and accepted_count(cohort) >= cohort.capacity:
        cohort.status = 'closed'; cohort.auto_closed = True; cohort.save(update_fields=['status', 'auto_closed'])
    audit(user, 'application_' + status, application_id=application.id)
    notify(application.student, 'Заявка принята' if status == 'accepted' else 'Заявка отклонена', f'{cohort.course.title}: {reason or ("Ждём вас на занятиях." if status == "accepted" else "Свяжитесь с учебным центром для уточнения.")}')
    return application


@transaction.atomic
def record_cash_payment(user, application_id, purpose):
    center = own_center(user, approved=True)
    if purpose not in {'booking', 'balance'}:
        raise ValidationError({'purpose': ['Выберите бронь или остаток курса.']})
    application = get_object_or_404(
        Application.objects.select_for_update(of=('self',)).select_related('cohort__course', 'student'),
        pk=application_id, cohort__center=center)
    if application.status != 'accepted':
        raise Conflict('Отметить оплату можно после принятия заявки.')
    if any(course_checkout_active(payment) for payment in application.payments.all()):
        raise Conflict('У ученика есть незавершённая онлайн-оплата. Дождитесь её результата.')
    succeeded = list(application.payments.filter(status='succeeded').values_list('amount', flat=True))
    paid = sum(succeeded, Decimal('0.00'))
    if purpose == 'booking':
        booking_paid = min(application.booking_fee_snapshot, paid)
        amount = application.booking_fee_snapshot - booking_paid
        if amount <= 0:
            raise Conflict('Бронь уже оплачена.')
    else:
        if paid < application.booking_fee_snapshot:
            raise Conflict('Сначала нужно оплатить бронь.')
        if application.booking_fee_snapshot > 0 and timezone.localdate() < application.cohort.start_date:
            raise Conflict('Остаток курса можно принять после начала занятий.')
        amount = application.price_snapshot - paid
        if amount <= 0:
            raise Conflict('Курс уже оплачен полностью.')
    payment = Payment.objects.create(
        application=application, purpose=purpose, method='cash', user=application.student,
        recorded_by=user, amount=amount, currency='KGS', status='succeeded',
        paid_at=timezone.now(), idempotency_key=f'cash-{application.pk}-{uuid4().hex}')
    audit(user, 'cash_payment_recorded', application_id=application.id, payment_id=payment.id,
        purpose=purpose, amount=str(amount))
    notify(application.student, 'Оплата получена',
        f'{application.cohort.course.title}: центр отметил оплату {amount} сом наличными.',
        link='/dashboard/student/applications')
    return payment


@transaction.atomic
def cancel_application(user, application_id):
    require_role(user, 'student')
    initial = get_object_or_404(Application, pk=application_id, student=user)
    cohort = Cohort.objects.select_for_update().get(pk=initial.cohort_id)
    application = Application.objects.select_for_update().get(pk=application_id)
    if application.status == 'cancelled': return application
    if application.status not in ['pending', 'accepted']: raise Conflict('Эту заявку нельзя отменить.')
    if any(course_checkout_active(payment) for payment in application.payments.all()):
        raise Conflict('Дождитесь завершения онлайн-оплаты, прежде чем отменять заявку.')
    if application.status == 'accepted' and application.payments.filter(status='succeeded').exists():
        raise Conflict('По заявке уже принята оплата. Обратитесь в учебный центр для решения вопроса о возврате.')
    application.status = 'cancelled'; application.save()
    if cohort.auto_closed and accepted_count(cohort) < cohort.capacity:
        cohort.status = 'open'; cohort.auto_closed = False; cohort.save(update_fields=['status', 'auto_closed'])
    audit(user, 'application_cancelled', application_id=application.id)
    notify(cohort.center.owner, 'Заявка отменена', f'Абитуриент отменил запись: {cohort.course.title}, {cohort.name}.')
    return application


DAYS = {'Пн': 1, 'Вт': 2, 'Ср': 3, 'Чт': 4, 'Пт': 5, 'Сб': 6, 'Вс': 7}


def parse_schedule(value):
    match = re.fullmatch(r'\s*((?:Пн|Вт|Ср|Чт|Пт|Сб|Вс)(?:\s*,\s*(?:Пн|Вт|Ср|Чт|Пт|Сб|Вс))*)\s*[·:]\s*(\d{2}:\d{2})\s*[-–—]\s*(\d{2}:\d{2})\s*', value)
    if not match: raise ValidationError({'schedule': ['Используйте формат: Пн, Ср, Пт · 15:00–16:30']})
    try: start, end = time.fromisoformat(match[2]), time.fromisoformat(match[3])
    except ValueError: raise ValidationError({'schedule': ['Некорректное время занятий.']})
    if end <= start: raise ValidationError({'schedule': ['Конец занятия должен быть позже начала.']})
    days = sorted({DAYS[item.strip()] for item in match[1].split(',')})
    return [(day, start, end) for day in days]


@transaction.atomic
def save_course_and_cohort(user, cohort_data, course_data=None, course_id=None, cohort_id=None):
    center = own_center(user)
    schedules = parse_schedule(cohort_data['schedule'])
    teacher_ids = cohort_data['teacher_ids']
    if cohort_id:
        cohort = get_object_or_404(Cohort.objects.select_for_update(), pk=cohort_id, center=center)
        course = cohort.course
        if course_id and course.id != course_id: raise ValidationError('Поток принадлежит другой программе.')
    else:
        cohort = None
        if course_id: course = get_object_or_404(Course, pk=course_id, center=center)
        else:
            course = Course.objects.create(center=center, category=Category.objects.get(name=course_data['subject']), title=course_data['title'], description=course_data['description'], program=course_data['program'], is_comprehensive=len(teacher_ids) > 1)
    teachers = list(Teacher.objects.filter(center=center, pk__in=teacher_ids))
    if len(teachers) != len(teacher_ids):
        raise ValidationError({'teacher_ids': ['Выберите преподавателей своего центра.']})
    teachers_by_id = {teacher.id: teacher for teacher in teachers}
    teachers = [teachers_by_id[teacher_id] for teacher_id in teacher_ids]
    enrolled = accepted_count(cohort) if cohort else 0
    if cohort_data['capacity'] < enrolled: raise Conflict('Нельзя уменьшить вместимость ниже числа зачисленных учеников.')
    fields = dict(course=course, center=center, teacher=teachers[0], name=cohort_data['name'], start_date=cohort_data['start'], end_date=cohort_data['end'], price=cohort_data['price'], booking_fee=cohort_data['booking_fee'], booking_fee_mode=cohort_data['booking_fee_mode'], capacity=cohort_data['capacity'], learning_format=cohort_data['format'], language=Language.objects.get(name=cohort_data['language']))
    if cohort:
        for key, value in fields.items(): setattr(cohort, key, value)
        if enrolled >= cohort.capacity: cohort.status = 'closed'; cohort.auto_closed = True
        elif cohort.auto_closed: cohort.status = 'open'; cohort.auto_closed = False
        cohort.save()
    else: cohort = Cohort.objects.create(**fields)
    cohort.teachers.set(teachers)
    cohort.schedules.all().delete()
    Schedule.objects.bulk_create([Schedule(cohort=cohort, day_of_week=day, start_time=start, end_time=end) for day, start, end in schedules])
    cohort.discounts.all().delete()
    if cohort_data['discount']:
        Discount.objects.create(cohort=cohort, percent=cohort_data['discount'], valid_from=timezone.localdate(), valid_until=cohort_data['discountUntil'])
    audit(user, 'cohort_saved', cohort_id=cohort.id, course_id=course.id)
    if not cohort_id:
        notify_favoriters(cohort)
    return course, cohort


@transaction.atomic
def register_trial(user, trial_id, data):
    require_role(user, 'student')
    trial = get_object_or_404(TrialTest.objects.select_for_update(of=('self',)).select_related('center'), pk=trial_id)
    if trial.center.verification_status != 'approved' or trial.starts_at <= timezone.now(): raise Conflict('Запись на тест закрыта.')
    existing = TrialRegistration.objects.filter(trial_test=trial, student=user).first()
    if existing and existing.status == 'registered': return existing, False
    if existing and existing.status == 'attended': raise Conflict('Этот тест уже посещён.')
    if (not existing or existing.status == 'cancelled') and trial.registrations.filter(status__in=['registered', 'pending_payment']).count() >= trial.capacity:
        raise Conflict('На тесте больше нет свободных мест.')
    values = dict(contact_name=data['name'], contact_phone=data['phone'], status='pending_payment' if trial.price > 0 else 'registered')
    created = existing is None or existing.status == 'cancelled'
    if existing:
        for key, value in values.items(): setattr(existing, key, value)
        existing.save(); registration = existing
    else: registration = TrialRegistration.objects.create(trial_test=trial, student=user, **values)
    audit(user, 'trial_booking_started' if trial.price > 0 else 'trial_registered', trial_test_id=trial.id)
    if trial.price <= 0:
        notify(user, 'Вы записаны на тест', f'{trial.title}: {timezone.localtime(trial.starts_at).strftime("%d.%m.%Y %H:%M")}.')
    return registration, created


@transaction.atomic
def cancel_trial(user, registration_id):
    require_role(user, 'student')
    initial = get_object_or_404(TrialRegistration, pk=registration_id, student=user)
    TrialTest.objects.select_for_update().get(pk=initial.trial_test_id)
    registration = TrialRegistration.objects.select_for_update().get(pk=registration_id)
    if registration.status in ['attended', 'missed'] or (
            registration.status == 'registered' and registration.trial_test.starts_at <= timezone.now()):
        raise Conflict('Запись на начавшийся тест отменить нельзя.')
    if registration.status == 'pending_payment' and registration.payments.filter(status='pending').exists():
        raise Conflict('Для этой записи открыта оплата. Дождитесь её завершения или истечения платёжной сессии.')
    registration.status = 'cancelled'; registration.save()
    audit(user, 'trial_cancelled', registration_id=registration.id)
    return registration


@transaction.atomic
def set_trial_result_format(user, trial_id, data):
    center = own_center(user)
    trial = get_object_or_404(TrialTest.objects.select_for_update(), pk=trial_id, center=center)
    result_format = data['result_format']
    subject = data.get('subject', trial.subject) if result_format == 'subject' else ''
    if trial.registrations.filter(result_published_at__isnull=False).exists():
        if (result_format, subject) != (trial.result_format, trial.subject):
            raise Conflict('Формат теста нельзя изменить после публикации результатов.')
        return trial
    trial.result_format = result_format
    trial.subject = subject
    trial.save(update_fields=['result_format', 'subject'])
    return trial


@transaction.atomic
def record_trial_outcome(user, trial_id, registration_id, data):
    center = own_center(user)
    trial = get_object_or_404(TrialTest.objects.select_for_update(), pk=trial_id, center=center)
    now = timezone.now()
    if now < trial.ends_at:
        raise Conflict('Результат можно записать после окончания теста.')
    registration = get_object_or_404(
        TrialRegistration.objects.select_for_update(), pk=registration_id, trial_test=trial)
    if registration.status not in TrialRegistration.CONFIRMED_STATUSES:
        raise Conflict('Результат доступен только для подтверждённой записи.')
    fields = apply_trial_outcome(trial, registration, data, now)
    registration.save(update_fields=fields)
    audit(user, 'trial_outcome_saved', registration_id=registration.id, outcome=data['outcome'])
    return registration


TRIAL_OUTCOME_FIELDS = ('status', 'attendance_confirmed_at', 'score', 'section_scores',
                        'result_subject', 'result_feedback', 'result_published_at')


def apply_trial_outcome(trial, registration, data, now, *, allow_mark_present=False):
    outcome = data['outcome']
    if outcome == 'missed' and registration.result_published_at:
        raise Conflict('По этой записи уже опубликован результат.')
    fields = ['status', 'attendance_confirmed_at']
    if outcome == 'publish':
        if registration.confirmed_status == 'missed' and not allow_mark_present:
            raise Conflict('Сначала отметьте, что ученик пришёл на тест.')
        scores = data.get('section_scores', {})
        if trial.result_format == 'general':
            if 'score' in data or set(scores) != set(TRIAL_GENERAL_SECTIONS):
                raise ValidationError('Укажите отдельный балл для каждого из четырёх разделов общего теста.')
            registration.score = None
            registration.section_scores = {section: scores[section] for section in TRIAL_GENERAL_SECTIONS}
            registration.result_subject = ''
        else:
            if 'score' not in data or 'section_scores' in data:
                raise ValidationError('Для предметного теста укажите один балл.')
            registration.score = data['score']
            registration.section_scores = {}
            registration.result_subject = (trial.subject or trial.title)[:100]
        registration.result_feedback = data['feedback']
        registration.result_published_at = now
        fields = TRIAL_OUTCOME_FIELDS
    registration.status = 'missed' if outcome == 'missed' else 'attended'
    registration.attendance_confirmed_at = now
    return fields


@transaction.atomic
def create_review(user, application_id, data):
    require_role(user, 'student')
    application = get_object_or_404(Application.objects.select_for_update(), pk=application_id, student=user)
    if application.status != 'accepted': raise Conflict('Отзыв доступен после принятия заявки.')
    if Review.objects.filter(application=application).exists(): raise Conflict('Отзыв для этой заявки уже отправлен.')
    review = Review.objects.create(application=application, rating=data['rating'], review_text=data['text'])
    audit(user, 'review_submitted', review_id=review.id)
    return review
