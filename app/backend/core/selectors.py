from functools import lru_cache

from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Avg, Count, Exists, OuterRef, Prefetch, Q, Sum
from django.utils import timezone
from .billing import payment_summary, payments_enabled
from .google_auth import enabled as google_enabled
from .models import (Application, AuditLog, CatalogRevision, Category, Center, CenterFavorite, City, Cohort, Course, CourseFavorite,
    CenterPhoto, Language, LessonAttendance, Notification, Payment, Review, StudentAvatar, Teacher, TrialRegistration, TrialTest, User)


PUBLIC_COURSES = Q(moderation_status='approved', center__verification_status='approved')


def profile(user):
    return {'id': user.id, 'name': user.full_name, 'email': user.email, 'phone': user.phone,
        'role': user.role.name, 'city': user.city.name if user.city else 'Бишкек',
        'school': user.school_name, 'blocked': user.is_blocked}


def trial_result(registration):
    published = registration.result_published_at
    return {'id': registration.id, 'status': registration.confirmed_status,
        'result': {
            'score': registration.score, 'subject': registration.result_subject,
            'sectionScores': registration.section_scores, 'feedback': registration.result_feedback,
            'totalScore': registration.result_total,
            'publishedAt': published.isoformat(),
        } if published else None}


def payment_ledger(filters):
    payments = Payment.objects.select_related(
        'application__cohort__course__center', 'application__student',
        'trial_registration__trial_test__center', 'trial_registration__student', 'user', 'recorded_by',
    )
    payments = payments.filter(**{
        field: filters[field] for field in ('status', 'method', 'purpose', 'environment') if filters.get(field)
    })
    query = filters.get('q')
    if query:
        match = (Q(user__full_name__icontains=query) | Q(application__cohort__course__title__icontains=query)
                 | Q(trial_registration__trial_test__title__icontains=query)
                 | Q(application__cohort__course__center__name__icontains=query)
                 | Q(trial_registration__trial_test__center__name__icontains=query))
        if query.isascii() and query.isdecimal() and len(query) <= 18:
            match |= Q(pk=int(query))
        payments = payments.filter(match)
    page = Paginator(payments.order_by('-created_at', '-pk'), 20).get_page(filters['page'])
    entries = []
    for payment in page:
        item = (payment.application.cohort.course if payment.application_id
                else payment.trial_registration.trial_test)
        payer = payment.user or (payment.application.student if payment.application_id else payment.trial_registration.student)
        entries.append({
            'id': payment.pk, 'title': item.title, 'center': item.center.name, 'payer': payer.full_name,
            'amount': str(payment.amount), 'currency': payment.currency, 'purpose': payment.purpose,
            'method': payment.method, 'environment': payment.environment, 'status': payment.status,
            'recordedBy': payment.recorded_by.full_name if payment.recorded_by_id else '',
            'createdAt': payment.created_at.isoformat(), 'paidAt': payment.paid_at.isoformat() if payment.paid_at else None,
        })
    return {'payments': entries, 'total': page.paginator.count, 'page': page.number, 'pages': page.paginator.num_pages}


def user_directory(query, page_number):
    users = User.objects.select_related('role', 'city').order_by('pk')
    if query:
        users = users.filter(Q(full_name__icontains=query) | Q(email__icontains=query) | Q(phone__icontains=query))
    page = Paginator(users, 25).get_page(page_number)
    return {'users': [profile(user) for user in page], 'total': page.paginator.count,
            'page': page.number, 'pages': page.paginator.num_pages}


def describe_courses(courses):
    cohorts = Cohort.objects.select_related('language', 'teacher').prefetch_related('teachers', 'schedules', 'discounts')
    courses = courses.select_related('category').prefetch_related(Prefetch('cohorts', queryset=cohorts)).order_by('id')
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
                'schedule': schedule, 'price': float(group.price), 'fee': float(group.booking_fee), 'bookingFeeMode': group.booking_fee_mode,
                'capacity': group.capacity,
                'format': group.learning_format, 'language': group.language.name, 'discount': float(discount.percent) if discount else 0,
                'discountUntil': str(discount.valid_until) if discount else '', 'teacher': group.teacher.full_name,
                'experience': group.teacher.experience_years, 'teacherIds': [teacher.id for teacher in group_teachers],
                'teachers': [{'id': teacher.id, 'name': teacher.full_name, 'experience': teacher.experience_years,
                    'subjects': teacher.subjects or ([teacher.specialization] if teacher.specialization else []),
                    'description': teacher.description} for teacher in group_teachers], 'status': group.status})
        course_payload.append({'id': c.id, 'centerId': c.center_id, 'title': c.title, 'category': c.category.name,
            'description': c.description, 'subject': c.category.name,
            'color': c.color, 'symbol': c.symbol, 'tags': [c.category.name], 'moderation': c.moderation_status,
            'reason': c.rejection_reason, 'program': c.program, 'isComprehensive': c.is_comprehensive, 'cohorts': cohort_payload})
    return course_payload


@lru_cache(maxsize=1)
def public_course_descriptions(revision):
    # PostgreSQL updates the revision in the same transaction as catalog edits.
    return describe_courses(Course.objects.filter(PUBLIC_COURSES))


def course_descriptions(role, user, own_center):
    if role == 'admin':
        return describe_courses(Course.objects.all())
    if role == 'center':
        return describe_courses(Course.objects.filter(PUBLIC_COURSES | Q(center=own_center)))
    private_courses = Course.objects.none()
    if role == 'student':
        applied = Application.objects.filter(student=user, cohort__course_id=OuterRef('pk'))
        private_courses = Course.objects.exclude(PUBLIC_COURSES).filter(Exists(applied))
    if connection.vendor == 'postgresql' and not connection.in_atomic_block:
        revision = CatalogRevision.objects.filter(pk=1).values_list('version', flat=True).first()
        if revision is not None:
            return sorted([*public_course_descriptions(revision), *describe_courses(private_courses)], key=lambda c: c['id'])
    return describe_courses(Course.objects.filter(PUBLIC_COURSES | Q(pk__in=private_courses.values('pk'))))


def bootstrap(user):
    authenticated = user.is_authenticated and not user.is_blocked
    account_role = user.role.name if authenticated else None
    workspace_role = getattr(user, '_workspace_role', account_role)
    role = workspace_role if authenticated else None
    owned_center = getattr(user, 'owned_center', None) if account_role in {'admin', 'center'} else None
    own_center = owned_center if role == 'center' else None
    avatar = StudentAvatar.objects.filter(user=user).values_list('updated_at', flat=True).first() if role == 'student' else None
    courses = course_descriptions(role, user, own_center)
    ids = [c['id'] for c in courses]
    visible_centers = Q(verification_status='approved') | Q(pk__in={c['centerId'] for c in courses})
    centers = Center.objects.filter(visible_centers)
    if role == 'admin': centers = Center.objects.all()
    elif own_center: centers = Center.objects.filter(visible_centers | Q(pk=own_center.pk))
    accepted = dict(Application.objects.filter(status='accepted').values_list('cohort_id').annotate(total=Count('id')))
    ratings = {r['application__cohort__course_id']: r for r in Review.objects.filter(moderation_status='approved').values('application__cohort__course_id').annotate(score=Avg('rating'), total=Count('id'))}
    course_payload = []
    for course in courses:
        rating = ratings.get(course['id'], {})
        course_payload.append({
            **course,
            'rating': float(rating.get('score') or 0),
            'reviews': rating.get('total', 0),
            'cohorts': [{**group, 'enrolled': accepted.get(group['id'], 0)} for group in course['cohorts']],
        })
    applications = Application.objects.none()
    if role == 'admin': applications = Application.objects.all()
    elif role == 'student': applications = Application.objects.filter(student=user)
    elif role == 'center': applications = Application.objects.filter(cohort__center=own_center)
    apps = []
    for a in applications.select_related('cohort', 'cohort__course').prefetch_related('payments').order_by('id'):
        summary = payment_summary(a)
        apps.append({'id': a.id, 'userId': a.student_id, 'cohortId': a.cohort_id, 'courseId': a.cohort.course_id,
            'centerId': a.cohort.center_id, 'name': a.contact_name, 'phone': a.contact_phone, 'comment': a.comment,
            'status': a.status, 'reason': a.decision_reason, 'price': str(a.price_snapshot),
            'bookingAmount': str(summary['booking_amount']), 'bookingPaid': summary['booking_paid'],
            'paidAmount': str(summary['paid']), 'bookingDue': str(summary['booking_due']),
            'balanceDue': str(summary['balance_due']), 'canPayBalance': summary['can_pay_balance'],
            'onlineCheckoutActive': summary['online_checkout_active'],
            'payment': summary['status'], 'paymentHistory': summary['history'], 'created': a.created_at.isoformat()})
    reviews = Review.objects.filter(moderation_status='approved', application__cohort__course_id__in=ids)
    if role == 'admin': reviews = Review.objects.all()
    elif role == 'student': reviews = Review.objects.filter(Q(moderation_status='approved', application__cohort__course_id__in=ids) | Q(application__student=user))
    trials = TrialTest.objects.filter(center__verification_status='approved')
    if role == 'admin': trials = TrialTest.objects.all()
    elif own_center: trials = TrialTest.objects.filter(Q(center__verification_status='approved') | Q(center=own_center))
    elif role == 'student':
        registered = TrialRegistration.objects.filter(student=user, trial_test_id=OuterRef('pk'))
        trials = TrialTest.objects.filter(Q(center__verification_status='approved') | Exists(registered))
    trials = trials.annotate(enrolled=Count('registrations', filter=Q(
        registrations__status__in=['registered', 'pending_payment', 'attended', 'missed'],
    )))
    registrations = TrialRegistration.objects.filter(student=user) if role == 'student' else TrialRegistration.objects.none()
    center_trial_attendance = {}
    if own_center:
        attendance = TrialRegistration.objects.filter(
            trial_test__center=own_center, status__in=TrialRegistration.CONFIRMED_STATUSES,
        ).values('trial_test_id').annotate(
            booked=Count('pk'), attended=Count('pk', filter=Q(status='attended', attendance_confirmed_at__isnull=False)),
        )
        center_trial_attendance = {
            row['trial_test_id']: {'booked': row['booked'], 'attended': row['attended']}
            for row in attendance
        }
    spending = {}
    course_attendance = {}
    if role == 'student':
        spending = Payment.objects.filter(user=user, status='succeeded').aggregate(
            courses=Sum('amount', filter=Q(application__isnull=False), default=0),
            tests=Sum('amount', filter=Q(trial_registration__isnull=False), default=0),
        )
        course_attendance = LessonAttendance.objects.filter(application__student=user, status='attended').aggregate(
            lessons=Count('pk'), minutes=Sum('lesson__duration_minutes', default=0),
        )
    logs = AuditLog.objects.select_related('user__role').order_by('-created_at')[:150] if role == 'admin' else []
    photo_visibility = Q(center__verification_status='approved')
    if own_center:
        photo_visibility |= Q(center=own_center)
    if role == 'admin':
        photo_visibility = Q()
    center_photos = {}
    photos = CenterPhoto.objects.filter(photo_visibility)
    for photo in photos.values('id', 'center_id', 'caption', 'kind').order_by('id'):
        center_photos.setdefault(photo['center_id'], []).append({
            'id': photo['id'], 'caption': photo['caption'], 'kind': photo['kind'],
        })
    return {'serverTime': timezone.now().isoformat(),
        'session': {'role': role, 'userId': user.id, 'centerId': owned_center.pk if owned_center else None,
        'avatarVersion': str(int(avatar.timestamp() * 1000000)) if avatar else None,
        'canSwitchRole': user.can_switch_workspace} if authenticated else None,
        'data': {
            'centers': [{'id': c.id, 'name': c.name, 'city': c.city.name, 'address': c.address, 'phone': c.phone,
                'description': c.description, 'trainingDescription': c.training_description, 'photos': center_photos.get(c.id, []),
                'websiteUrl': c.website_url, 'instagramUrl': c.instagram_url, 'tiktokUrl': c.tiktok_url, 'facebookUrl': c.facebook_url,
                'color': c.color, 'mark': c.mark, 'status': c.verification_status, 'reason': c.rejection_reason}
                for c in centers.select_related('city').order_by('id')],
            'courses': course_payload, 'applications': apps,
            'teachers': [{'id': teacher.id, 'centerId': teacher.center_id, 'name': teacher.full_name,
                'experience': teacher.experience_years,
                'subjects': teacher.subjects or ([teacher.specialization] if teacher.specialization else []),
                'description': teacher.description}
                for teacher in Teacher.objects.filter(center=own_center).order_by('full_name', 'id')] if own_center else [],
            'trials': [{'id': t.id, 'centerId': t.center_id, 'title': t.title, 'subject': t.subject, 'date': t.starts_at.isoformat(),
                'endsAt': t.ends_at.isoformat(), 'duration': t.duration_minutes, 'resultFormat': t.result_format,
                'price': float(t.price), 'capacity': t.capacity, 'enrolled': t.enrolled, 'address': t.address, 'description': t.description}
                for t in trials.order_by('starts_at')],
            'trialRegistrations': [{**trial_result(r), 'testId': r.trial_test_id, 'userId': r.student_id,
                'preparationMinutes': r.preparation_minutes,
                'price': float(r.trial_test.price), 'paymentPending': any(p.status == 'pending' for p in r.payments.all()),
                'paymentFailed': any(p.status == 'failed' for p in r.payments.all())} for r in registrations.select_related('trial_test').prefetch_related('payments')],
            'studySpending': {key: str(amount) for key, amount in spending.items()},
            'courseAttendance': course_attendance,
            'centerTrialAttendance': center_trial_attendance,
            'reviews': [{'id': r.id, 'applicationId': r.application_id, 'courseId': r.application.cohort.course_id,
                'name': r.application.student.full_name, 'rating': r.rating, 'text': r.review_text, 'status': r.moderation_status,
                'date': r.created_at.isoformat()} for r in reviews.select_related('application__cohort', 'application__student')],
            'users': [profile(user)] if authenticated else [],
            'userCount': User.objects.count() if role == 'admin' else None,
            'categories': list(Category.objects.order_by('id').values_list('name', flat=True)),
            'cities': list(City.objects.order_by('id').values_list('name', flat=True)),
            'languages': list(Language.objects.order_by('id').values_list('name', flat=True)),
            'favorites': list(CourseFavorite.objects.filter(user=user).values_list('course_id', flat=True)) if role == 'student' else [],
            'favoriteCenters': list(CenterFavorite.objects.filter(user=user).values_list('center_id', flat=True)) if role == 'student' else [],
            'paymentsEnabled': payments_enabled(),
            'googleAuth': google_enabled(),
            'logs': [{'id': l.id, 'actor': l.user.full_name if l.user else 'Система', 'action': l.action,
                'details': ', '.join(f'{k}: {v}' for k, v in l.details.items()), 'date': l.created_at.isoformat()} for l in logs],
            'notifications': [{'id': n.id, 'title': n.title, 'message': n.message, 'link': n.link, 'read': n.is_read, 'date': n.created_at.isoformat()}
                for n in Notification.objects.filter(user=user)[:100]] if authenticated else [],
        }}
