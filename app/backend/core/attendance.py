from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import Application, Cohort, CourseLesson, LessonAttendance
from .services import audit, own_center


def roster(cohort, lesson):
    eligible = Q(status='accepted')
    if lesson:
        eligible |= Q(lesson_attendance__lesson=lesson)
    return Application.objects.filter(eligible, cohort=cohort).distinct()


def time_label(value):
    return value.strftime('%H:%M') if value else ''


def lesson_key(lesson):
    return {'date': lesson.date.isoformat(), 'startTime': time_label(lesson.start_time)}


def lesson_data(cohort, selection):
    today = timezone.localdate()
    day = selection.get('date', min(today, cohort.end_date))
    start = selection.get('start_time')
    lessons = cohort.lessons.filter(date=day)
    if start is not None:
        lessons = lessons.filter(start_time=start)
    lesson = lessons.order_by('start_time').first()
    schedule = list(cohort.schedules.filter(day_of_week=day.isoweekday()))
    if start is None:
        start = lesson.start_time if lesson else schedule[0].start_time if schedule else None

    duration = lesson.duration_minutes if lesson else None
    if duration is None and start is not None:
        scheduled = next((slot for slot in schedule if time_label(slot.start_time) == time_label(start)), None)
        if scheduled:
            duration = int((datetime.combine(day, scheduled.end_time)
                            - datetime.combine(day, scheduled.start_time)).total_seconds() / 60)
    marks = dict(lesson.attendance.values_list('application_id', 'status')) if lesson else {}
    return {
        'date': day.isoformat(), 'startTime': time_label(start), 'durationMinutes': duration,
        'saved': lesson is not None,
        'canSave': cohort.center.verification_status == 'approved',
        'available': start is not None and (lesson is not None or cohort.start_date <= day <= min(today, cohort.end_date)),
        'today': today.isoformat(),
        'lessons': [lesson_key(item) for item in cohort.lessons.all()[:12]],
        'students': [
            {'id': enrolled.pk, 'name': enrolled.contact_name, 'status': marks.get(enrolled.pk, 'unmarked')}
            for enrolled in roster(cohort, lesson).order_by('contact_name', 'pk')
        ],
    }


def get_attendance(user, cohort_id, selection):
    center = own_center(user)
    cohort = get_object_or_404(Cohort.objects.select_related('center').filter(center=center), pk=cohort_id)
    return lesson_data(cohort, selection)


@transaction.atomic
def save_attendance(user, cohort_id, data):
    center = own_center(user, approved=True)
    cohort = get_object_or_404(Cohort.objects.select_for_update().filter(center=center), pk=cohort_id)
    day, start = data['date'], data['start_time']
    lesson = cohort.lessons.filter(date=day, start_time=start).first()
    if lesson is None and not cohort.start_date <= day <= cohort.end_date:
        raise ValidationError({'date': 'Выберите дату в пределах обучения потока.'})
    duration = data.get('duration_minutes', lesson.duration_minutes if lesson else None)
    if duration is None:
        raise ValidationError({'duration_minutes': 'Укажите длительность занятия.'})
    starts_at = datetime.combine(day, start, tzinfo=timezone.get_current_timezone())
    if starts_at + timedelta(minutes=duration) > timezone.now():
        raise ValidationError('Посещаемость можно сохранить после окончания занятия.')

    submitted = {mark['application_id']: mark['status'] for mark in data['marks']}
    allowed = set(roster(cohort, lesson).filter(pk__in=submitted).values_list('pk', flat=True))
    if allowed != submitted.keys():
        raise ValidationError('В списке есть ученики, не зачисленные в этот поток.')

    created = lesson is None
    duration_changed = bool(lesson and lesson.duration_minutes != duration)
    if created:
        lesson = CourseLesson.objects.create(cohort=cohort, date=day, start_time=start, duration_minutes=duration)
    elif duration_changed:
        lesson.duration_minutes = duration
        lesson.save(update_fields=['duration_minutes'])

    existing = dict(lesson.attendance.filter(application_id__in=submitted).values_list('application_id', 'status'))
    changes = {pk: status for pk, status in submitted.items() if status != existing.get(pk, 'unmarked')}
    cleared = [pk for pk, status in changes.items() if status == 'unmarked']
    lesson.attendance.filter(application_id__in=cleared).delete()
    LessonAttendance.objects.bulk_create([
        LessonAttendance(lesson=lesson, application_id=pk, status=status)
        for pk, status in changes.items() if status != 'unmarked'
    ], update_conflicts=True, update_fields=['status'], unique_fields=['lesson', 'application'])
    if created or duration_changed or changes:
        audit(user, 'course_attendance_saved', cohort_id=cohort.pk, lesson_id=lesson.pk, changed=len(changes))
    return lesson_data(cohort, data)
