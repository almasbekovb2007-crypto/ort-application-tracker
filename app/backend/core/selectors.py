from django.db.models import Avg, Count, Q
from .billing import payment_status, payments_enabled
from .google_auth import enabled as google_enabled
from .models import (Application, AuditLog, Category, Center, City, Cohort, Course,
    Language, Notification, Review, Teacher, TrialRegistration, TrialTest, User)


def profile(user):
    return {'id': user.id, 'name': user.full_name, 'email': user.email, 'phone': user.phone,
        'role': user.role.name, 'city': user.city.name if user.city else 'Бишкек',
        'school': user.school_name, 'blocked': user.is_blocked}


def bootstrap(user):
    authenticated = user.is_authenticated and not user.is_blocked
    role = user.role.name if authenticated else None
    own_center = Center.objects.filter(owner=user).first() if role == 'center' else None
    public = Q(moderation_status='approved', center__verification_status='approved')
    courses = Course.objects.filter(public)
    if role == 'admin': courses = Course.objects.all()
    elif role == 'center': courses = Course.objects.filter(public | Q(center=own_center))
    elif role == 'student': courses = Course.objects.filter(public | Q(cohorts__applications__student=user)).distinct()
    courses = list(courses.select_related('center', 'category').prefetch_related('cohorts__language', 'cohorts__teacher', 'cohorts__teachers', 'cohorts__schedules', 'cohorts__discounts').order_by('id'))
    ids = [c.id for c in courses]
    centers = Center.objects.filter(Q(verification_status='approved') | Q(courses__id__in=ids)).distinct()
    if role == 'admin': centers = Center.objects.all()
    elif own_center: centers = Center.objects.filter(Q(verification_status='approved') | Q(pk=own_center.id) | Q(courses__id__in=ids)).distinct()
    accepted = dict(Application.objects.filter(status='accepted').values_list('cohort_id').annotate(total=Count('id')))
    ratings = {r['application__cohort__course_id']: r for r in Review.objects.filter(moderation_status='approved').values('application__cohort__course_id').annotate(score=Avg('rating'), total=Count('id'))}
    course_payload = []
    day_names = {1: 'Пн', 2: 'Вт', 3: 'Ср', 4: 'Чт', 5: 'Пт', 6: 'Сб', 7: 'Вс'}
    for c in courses:
        cohort_payload = []
        for group in c.cohorts.all():
            group_teachers = list(group.teachers.all()) or [group.teacher]
            group_teachers = sorted(group_teachers, key=lambda teacher: (teacher.id != group.teacher_id, teacher.id))
            schedules = list(group.schedules.all())
            schedule = ', '.join(day_names[s.day_of_week] for s in schedules)
            if schedules: schedule += ' · ' + schedules[0].start_time.strftime('%H:%M') + '–' + schedules[0].end_time.strftime('%H:%M')
            discounts = sorted(group.discounts.all(), key=lambda d: d.valid_until, reverse=True)
            discount = discounts[0] if discounts else None
            cohort_payload.append({'id': group.id, 'name': group.name, 'start': str(group.start_date), 'end': str(group.end_date),
                'schedule': schedule, 'price': float(group.price), 'fee': 0, 'capacity': group.capacity, 'enrolled': accepted.get(group.id, 0),
                'format': group.learning_format, 'language': group.language.name, 'discount': float(discount.percent) if discount else 0,
                'discountUntil': str(discount.valid_until) if discount else '', 'teacher': group.teacher.full_name,
                'experience': group.teacher.experience_years, 'teacherIds': [teacher.id for teacher in group_teachers],
                'teachers': [{'id': teacher.id, 'name': teacher.full_name, 'experience': teacher.experience_years,
                    'subjects': teacher.subjects or ([teacher.specialization] if teacher.specialization else []),
                    'description': teacher.description} for teacher in group_teachers], 'status': group.status})
        r = ratings.get(c.id, {})
        course_payload.append({'id': c.id, 'centerId': c.center_id, 'title': c.title, 'category': c.category.name,
            'description': c.description, 'subject': c.category.name, 'rating': float(r.get('score') or 0), 'reviews': r.get('total', 0),
            'color': c.color, 'symbol': c.symbol, 'tags': [c.category.name], 'moderation': c.moderation_status,
            'reason': c.rejection_reason, 'program': c.program, 'isComprehensive': c.is_comprehensive, 'cohorts': cohort_payload})
    applications = Application.objects.none()
    if role == 'admin': applications = Application.objects.all()
    elif role == 'student': applications = Application.objects.filter(student=user)
    elif role == 'center': applications = Application.objects.filter(cohort__center=own_center)
    apps = [{'id': a.id, 'userId': a.student_id, 'cohortId': a.cohort_id, 'courseId': a.cohort.course_id,
        'centerId': a.cohort.center_id, 'name': a.contact_name, 'phone': a.contact_phone, 'comment': a.comment,
        'status': a.status, 'reason': a.decision_reason, 'price': str(a.price_snapshot), 'fee': 0, 'payment': payment_status(a),
        'created': a.created_at.isoformat()} for a in applications.select_related('cohort', 'payment').order_by('id')]
    reviews = Review.objects.filter(moderation_status='approved', application__cohort__course_id__in=ids)
    if role == 'admin': reviews = Review.objects.all()
    elif role == 'student': reviews = Review.objects.filter(Q(moderation_status='approved', application__cohort__course_id__in=ids) | Q(application__student=user))
    trials = TrialTest.objects.filter(center__verification_status='approved')
    if role == 'admin': trials = TrialTest.objects.all()
    elif own_center: trials = TrialTest.objects.filter(Q(center__verification_status='approved') | Q(center=own_center))
    elif role == 'student': trials = TrialTest.objects.filter(Q(center__verification_status='approved') | Q(registrations__student=user)).distinct()
    registrations = TrialRegistration.objects.filter(student=user) if role == 'student' else TrialRegistration.objects.none()
    users = User.objects.all() if role == 'admin' else User.objects.filter(pk=user.pk) if authenticated else User.objects.none()
    logs = AuditLog.objects.select_related('user__role').order_by('-created_at')[:150] if role == 'admin' else []
    return {'session': {'role': role, 'userId': user.id, 'centerId': own_center.id if own_center else None} if authenticated else None,
        'data': {
            'centers': [{'id': c.id, 'name': c.name, 'city': c.city.name, 'address': c.address, 'phone': c.phone,
                'description': c.description, 'color': c.color, 'mark': c.mark, 'status': c.verification_status, 'reason': c.rejection_reason}
                for c in centers.select_related('city').order_by('id')],
            'courses': course_payload, 'applications': apps,
            'teachers': [{'id': teacher.id, 'centerId': teacher.center_id, 'name': teacher.full_name,
                'experience': teacher.experience_years,
                'subjects': teacher.subjects or ([teacher.specialization] if teacher.specialization else []),
                'description': teacher.description}
                for teacher in Teacher.objects.filter(center=own_center).order_by('full_name', 'id')] if own_center else [],
            'trials': [{'id': t.id, 'centerId': t.center_id, 'title': t.title, 'date': t.starts_at.isoformat(), 'duration': t.duration_minutes,
                'price': 0, 'capacity': t.capacity, 'enrolled': t.registrations.filter(status='registered').count(), 'address': t.address, 'description': t.description}
                for t in trials.order_by('starts_at')],
            'trialRegistrations': [{'id': r.id, 'testId': r.trial_test_id, 'userId': r.student_id, 'status': r.status} for r in registrations],
            'reviews': [{'id': r.id, 'applicationId': r.application_id, 'courseId': r.application.cohort.course_id,
                'name': r.application.student.full_name, 'rating': r.rating, 'text': r.review_text, 'status': r.moderation_status,
                'date': r.created_at.isoformat()} for r in reviews.select_related('application__cohort', 'application__student')],
            'users': [profile(u) for u in users.select_related('role', 'city').order_by('id')],
            'categories': list(Category.objects.order_by('id').values_list('name', flat=True)),
            'cities': list(City.objects.order_by('id').values_list('name', flat=True)),
            'languages': list(Language.objects.order_by('id').values_list('name', flat=True)),
            'favorites': [],
            'paymentsEnabled': payments_enabled(),
            'googleAuth': google_enabled(),
            'logs': [{'id': l.id, 'actor': l.user.full_name if l.user else 'Система', 'action': l.action,
                'details': ', '.join(f'{k}: {v}' for k, v in l.details.items()), 'date': l.created_at.isoformat()} for l in logs],
            'notifications': [{'id': n.id, 'title': n.title, 'message': n.message, 'read': n.is_read, 'date': n.created_at.isoformat()}
                for n in Notification.objects.filter(user=user)[:100]] if authenticated else [],
        }}
