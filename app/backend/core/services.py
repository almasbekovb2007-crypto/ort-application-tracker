import re
from datetime import time
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from .errors import Conflict
from .models import (Application, AuditLog, Category, Center, Cohort, Course, Discount,
    Language, Notification, Review, Schedule, Teacher, TrialRegistration, TrialTest)


def require_role(user, role):
    if not user.is_authenticated or user.is_blocked or user.role.name != role:
        raise PermissionDenied('Недостаточно прав для этого действия.')


def own_center(user, approved=False):
    require_role(user, 'center')
    center = get_object_or_404(Center, owner=user)
    if approved and center.verification_status != 'approved': raise PermissionDenied('Дождитесь проверки центра администратором.')
    return center


def audit(user, action, **details):
    AuditLog.objects.create(user=user if user.is_authenticated else None, action=action, details=details)


def notify(user, title, message):
    Notification.objects.create(user=user, title=title, message=message[:1000])


def public_cohort(cohort):
    return cohort.course.moderation_status == 'approved' and cohort.center.verification_status == 'approved'


def final_price(cohort):
    today = timezone.localdate()
    discounts = [d for d in cohort.discounts.all() if d.valid_from <= today <= d.valid_until]
    discount = max((d.percent for d in discounts), default=Decimal('0'))
    return (cohort.price * (1 - discount / Decimal('100'))).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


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
    values = dict(contact_name=data['name'], contact_phone=data['phone'], comment=data['comment'], status='pending', price_snapshot=final_price(cohort), decision_reason='')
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
def cancel_application(user, application_id):
    require_role(user, 'student')
    initial = get_object_or_404(Application, pk=application_id, student=user)
    cohort = Cohort.objects.select_for_update().get(pk=initial.cohort_id)
    application = Application.objects.select_for_update().get(pk=application_id)
    if application.status == 'cancelled': return application
    if application.status not in ['pending', 'accepted']: raise Conflict('Эту заявку нельзя отменить.')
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
    if cohort_id:
        cohort = get_object_or_404(Cohort.objects.select_for_update(), pk=cohort_id, center=center)
        course = cohort.course
        if course_id and course.id != course_id: raise ValidationError('Поток принадлежит другой программе.')
    else:
        cohort = None
        if course_id: course = get_object_or_404(Course, pk=course_id, center=center)
        else:
            course = Course.objects.create(center=center, category=Category.objects.get(name=course_data['subject']), title=course_data['title'], description=course_data['description'], program=course_data['program'], is_comprehensive=course_data['is_comprehensive'])
    teacher_ids = cohort_data['teacher_ids']
    if len(teacher_ids) > (4 if course.is_comprehensive else 1):
        raise ValidationError({'teacher_ids': ['Для одного направления можно выбрать одного преподавателя; для комплексной программы — до четырёх.']})
    teachers = list(Teacher.objects.filter(center=center, pk__in=teacher_ids))
    if len(teachers) != len(teacher_ids):
        raise ValidationError({'teacher_ids': ['Выберите преподавателей своего центра.']})
    teachers_by_id = {teacher.id: teacher for teacher in teachers}
    teachers = [teachers_by_id[teacher_id] for teacher_id in teacher_ids]
    enrolled = accepted_count(cohort) if cohort else 0
    if cohort_data['capacity'] < enrolled: raise Conflict('Нельзя уменьшить вместимость ниже числа зачисленных учеников.')
    fields = dict(course=course, center=center, teacher=teachers[0], name=cohort_data['name'], start_date=cohort_data['start'], end_date=cohort_data['end'], price=cohort_data['price'], booking_fee=0, capacity=cohort_data['capacity'], learning_format=cohort_data['format'], language=Language.objects.get(name=cohort_data['language']))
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
    return course, cohort


@transaction.atomic
def register_trial(user, trial_id, data):
    require_role(user, 'student')
    trial = get_object_or_404(TrialTest.objects.select_for_update(of=('self',)).select_related('center'), pk=trial_id)
    if trial.center.verification_status != 'approved' or trial.starts_at <= timezone.now(): raise Conflict('Запись на тест закрыта.')
    existing = TrialRegistration.objects.filter(trial_test=trial, student=user).first()
    if existing and existing.status == 'registered': return existing, False
    if existing and existing.status == 'attended': raise Conflict('Этот тест уже посещён.')
    if trial.registrations.filter(status='registered').count() >= trial.capacity: raise Conflict('На тесте больше нет свободных мест.')
    values = dict(contact_name=data['name'], contact_phone=data['phone'], status='registered')
    if existing:
        for key, value in values.items(): setattr(existing, key, value)
        existing.save(); registration = existing
    else: registration = TrialRegistration.objects.create(trial_test=trial, student=user, **values)
    audit(user, 'trial_registered', trial_test_id=trial.id)
    notify(user, 'Вы записаны на тест', f'{trial.title}: {timezone.localtime(trial.starts_at).strftime("%d.%m.%Y %H:%M")}.')
    return registration, True


@transaction.atomic
def cancel_trial(user, registration_id):
    require_role(user, 'student')
    initial = get_object_or_404(TrialRegistration, pk=registration_id, student=user)
    TrialTest.objects.select_for_update().get(pk=initial.trial_test_id)
    registration = TrialRegistration.objects.select_for_update().get(pk=registration_id)
    if registration.status == 'attended': raise Conflict('Посещённый тест отменить нельзя.')
    registration.status = 'cancelled'; registration.save()
    audit(user, 'trial_cancelled', registration_id=registration.id)
    return registration


@transaction.atomic
def create_review(user, application_id, data):
    require_role(user, 'student')
    application = get_object_or_404(Application.objects.select_for_update(), pk=application_id, student=user)
    if application.status != 'accepted': raise Conflict('Отзыв доступен после принятия заявки.')
    if Review.objects.filter(application=application).exists(): raise Conflict('Отзыв для этой заявки уже отправлен.')
    review = Review.objects.create(application=application, rating=data['rating'], review_text=data['text'])
    audit(user, 'review_submitted', review_id=review.id)
    return review
