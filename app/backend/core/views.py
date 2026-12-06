from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, transaction, IntegrityError
from django.db.models import Q
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from . import selectors, services
from .errors import Conflict
from .models import (Application, Category, Center, City, Cohort, Course, Language, Notification,
    Review, Role, Teacher, TrialRegistration, TrialTest, User)
from .serializers import (ApplicationSerializer, CohortSerializer, ContactSerializer, CourseSerializer,
    LoginSerializer, ProfileSerializer, RegisterSerializer, ReviewSerializer, TeacherSerializer, TrialSerializer, validated)


class LoginThrottle(AnonRateThrottle): scope = 'login'
class RegisterThrottle(AnonRateThrottle): scope = 'register'


def csrf_failure(request, reason=''):
    return JsonResponse({'error': {'message': 'Проверка безопасности не пройдена. Обновите страницу и повторите действие.'}}, status=403)


@api_view(['GET'])
@permission_classes([AllowAny])
def health(request):
    with connection.cursor() as cursor: cursor.execute('SELECT 1')
    return Response({'status': 'ok', 'payments_enabled': False})


@ensure_csrf_cookie
@api_view(['GET'])
@permission_classes([AllowAny])
def csrf(request): return Response({'csrfToken': get_token(request)})


@ensure_csrf_cookie
@api_view(['GET'])
@permission_classes([AllowAny])
def bootstrap(request):
    get_token(request)
    return Response(selectors.bootstrap(request.user))


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([LoginThrottle])
def auth_login(request):
    SessionAuthentication().enforce_csrf(request)
    data = validated(LoginSerializer, request.data)
    user = authenticate(request, email=data['email'].lower(), password=data['password'])
    if user is None: raise PermissionDenied('Неверная почта или пароль, либо доступ к аккаунту заблокирован.')
    login(request, user)
    services.audit(user, 'login')
    return Response({'user': selectors.profile(user)})


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([RegisterThrottle])
def auth_register(request):
    SessionAuthentication().enforce_csrf(request)
    data = validated(RegisterSerializer, request.data)
    try:
        with transaction.atomic():
            role = Role.objects.get(name=data['role'])
            city = City.objects.order_by('id').first()
            if not city: raise Conflict('Справочник городов пока не настроен.')
            user = User.objects.create_user(email=data['email'], password=data['password'], full_name=data['name'], phone=data['phone'], role=role, city=city)
            if role.name == 'center':
                Center.objects.create(owner=user, city=city, name=data['name'], address='Укажите адрес центра', phone=data['phone'], description='Заполните профиль центра.', mark=data['name'][0])
            services.audit(user, 'registered', role=role.name)
    except IntegrityError: raise Conflict('Пользователь с такой почтой уже существует.')
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    return Response({'user': selectors.profile(user)}, status=201)


@csrf_protect
@api_view(['POST'])
@permission_classes([AllowAny])
def auth_logout(request):
    SessionAuthentication().enforce_csrf(request)
    if request.user.is_authenticated: services.audit(request.user, 'logout')
    logout(request)
    return Response({'ok': True})


@api_view(['GET', 'PATCH'])
def me(request):
    if request.method == 'GET': return Response(selectors.profile(request.user))
    data = validated(ProfileSerializer, request.data)
    if User.objects.filter(email__iexact=data['email']).exclude(pk=request.user.pk).exists(): raise Conflict('Эта почта уже используется.')
    with transaction.atomic():
        u = request.user; u.full_name = data['name']; u.email = data['email'].lower(); u.phone = data['phone']
        u.city = City.objects.get(name=data['city']); u.school_name = data.get('school', u.school_name); u.save()
        if u.role.name == 'center':
            center = services.own_center(u)
            center.name = data['name']; center.phone = data['phone']; center.city = u.city
            center.address = data.get('address', center.address); center.description = data.get('description', center.description)
            center.save()
        services.audit(u, 'profile_updated')
    return Response(selectors.profile(u))


@api_view(['POST'])
def change_password(request):
    old, new = request.data.get('old_password', ''), request.data.get('new_password', '')
    if not isinstance(old, str) or not isinstance(new, str) or len(new) > 128: raise ValidationError('Некорректный пароль.')
    if not request.user.check_password(old): raise ValidationError('Текущий пароль указан неверно.')
    try: validate_password(new, request.user)
    except DjangoValidationError as error: raise ValidationError(error.messages)
    request.user.set_password(new); request.user.save(update_fields=['password'])
    update_session_auth_hash(request, request.user)
    services.audit(request.user, 'password_changed')
    return Response({'ok': True})


@api_view(['POST'])
def applications(request):
    data = validated(ApplicationSerializer, request.data)
    application, created = services.apply_to_cohort(request.user, data)
    return Response({'id': application.id, 'status': application.status}, status=201 if created else 200)


@api_view(['POST'])
def application_cancel(request, pk):
    application = services.cancel_application(request.user, pk)
    return Response({'id': application.id, 'status': application.status})


@api_view(['POST'])
def application_decide(request, pk, decision):
    if decision not in ['accept', 'reject']: raise ValidationError('Неизвестное действие.')
    reason = str(request.data.get('reason', ''))[:1000]
    application = services.decide_application(request.user, pk, 'accepted' if decision == 'accept' else 'rejected', reason)
    return Response({'id': application.id, 'status': application.status})


@api_view(['POST'])
def review_create(request, pk):
    review = services.create_review(request.user, pk, validated(ReviewSerializer, request.data))
    return Response({'id': review.id, 'status': review.moderation_status}, status=201)


def course_data(data):
    values = dict(data)
    if isinstance(values.get('program'), str): values['program'] = [line.strip() for line in values['program'].splitlines() if line.strip()]
    return validated(CourseSerializer, values)


@api_view(['POST'])
def teacher_create(request):
    center = services.own_center(request.user)
    data = validated(TeacherSerializer, request.data)
    if Teacher.objects.filter(center=center, full_name__iexact=data['full_name']).exists():
        raise Conflict('Преподаватель с таким именем уже добавлен.')
    try:
        with transaction.atomic():
            teacher = Teacher.objects.create(center=center, **data)
            services.audit(request.user, 'teacher_created', teacher_id=teacher.id)
    except IntegrityError: raise Conflict('Преподаватель с таким именем уже добавлен.')
    return Response({'id': teacher.id}, status=201)


@api_view(['PATCH'])
def teacher_edit(request, pk):
    center = services.own_center(request.user)
    data = validated(TeacherSerializer, request.data)
    with transaction.atomic():
        teacher = get_object_or_404(Teacher.objects.select_for_update(), pk=pk, center=center)
        if Teacher.objects.filter(center=center, full_name__iexact=data['full_name']).exclude(pk=pk).exists():
            raise Conflict('Преподаватель с таким именем уже добавлен.')
        for field, value in data.items(): setattr(teacher, field, value)
        try: teacher.save()
        except IntegrityError: raise Conflict('Преподаватель с таким именем уже добавлен.')
        services.audit(request.user, 'teacher_updated', teacher_id=teacher.id)
    return Response({'id': teacher.id})


@api_view(['POST'])
def course_create(request):
    data = dict(request.data)
    if data.get('discountUntil') == '': data['discountUntil'] = None
    c, group = services.save_course_and_cohort(request.user, validated(CohortSerializer, data), course_data(data))
    return Response({'id': c.id, 'cohort_id': group.id}, status=201)


@api_view(['PATCH'])
def course_edit(request, pk):
    center = services.own_center(request.user)
    data = course_data(request.data)
    with transaction.atomic():
        course = get_object_or_404(Course.objects.select_for_update(), pk=pk, center=center)
        if not data['is_comprehensive'] and any(group.teachers.count() > 1 for group in course.cohorts.all()):
            raise ValidationError('Сначала оставьте по одному преподавателю в каждом потоке.')
        course.title = data['title']; course.description = data['description']; course.program = data['program']
        course.is_comprehensive = data['is_comprehensive']
        course.category = Category.objects.get(name=data['subject']); course.moderation_status = 'pending'; course.rejection_reason = ''; course.save()
        services.audit(request.user, 'course_updated', course_id=course.id)
    return Response({'id': course.id, 'status': course.moderation_status})


@api_view(['POST', 'PATCH'])
def cohort_save(request, course_id=None, pk=None):
    data = dict(request.data)
    if data.get('discountUntil') == '': data['discountUntil'] = None
    c, cohort = services.save_course_and_cohort(request.user, validated(CohortSerializer, data), course_id=course_id, cohort_id=pk)
    return Response({'id': cohort.id}, status=200 if pk else 201)


@api_view(['POST'])
def cohort_toggle(request, pk, action):
    if action not in ['open', 'close']: raise ValidationError('Неизвестное действие.')
    center = services.own_center(request.user)
    with transaction.atomic():
        cohort = get_object_or_404(Cohort.objects.select_for_update(), pk=pk, center=center)
        if action == 'open':
            if not services.public_cohort(cohort): raise Conflict('Сначала центр и программа должны пройти модерацию.')
            if services.accepted_count(cohort) >= cohort.capacity: raise Conflict('Нет свободных мест.')
            if cohort.end_date < timezone.localdate(): raise Conflict('Этот поток уже завершён.')
        cohort.status = 'open' if action == 'open' else 'closed'; cohort.auto_closed = False; cohort.save()
        services.audit(request.user, 'cohort_' + action, cohort_id=pk)
    return Response({'ok': True})


@api_view(['POST'])
def trial_create(request):
    center = services.own_center(request.user)
    data = validated(TrialSerializer, request.data)
    with transaction.atomic():
        t = TrialTest.objects.create(center=center, title=data['title'], description=data['description'], starts_at=data['starts_at'], duration_minutes=data['duration'], capacity=data['capacity'], address=data['address'], price=0)
        services.audit(request.user, 'trial_created', trial_id=t.id)
    return Response({'id': t.id}, status=201)


@api_view(['POST'])
def trial_register(request, pk):
    r, created = services.register_trial(request.user, pk, validated(ContactSerializer, request.data))
    return Response({'id': r.id}, status=201 if created else 200)


@api_view(['POST'])
def trial_cancel(request, pk):
    r = services.cancel_trial(request.user, pk)
    return Response({'id': r.id, 'status': r.status})


@api_view(['POST'])
def moderate(request, kind, pk, decision):
    if decision not in ['approve', 'reject']: raise ValidationError('Неизвестное действие.')
    services.require_role(request.user, 'admin')
    model = {'centers': Center, 'courses': Course, 'reviews': Review}.get(kind)
    if model is None: raise ValidationError('Недопустимый раздел.')
    reason = str(request.data.get('reason', ''))[:1000]
    if decision == 'reject' and not reason.strip(): raise ValidationError('Укажите причину отклонения.')
    status = 'approved' if decision == 'approve' else 'rejected'
    with transaction.atomic():
        target = get_object_or_404(model.objects.select_for_update(), pk=pk)
        if kind == 'centers': target.verification_status = status
        else: target.moderation_status = status
        if hasattr(target, 'rejection_reason'): target.rejection_reason = reason if status == 'rejected' else ''
        target.save()
        services.audit(request.user, 'moderated_' + kind, object_id=pk, decision=status)
        if kind == 'centers': recipient = target.owner
        elif kind == 'courses': recipient = target.center.owner
        else: recipient = target.application.student
        services.notify(recipient, 'Результат модерации', f'{getattr(target, "name", None) or getattr(target, "title", "Отзыв")}: {"одобрено" if status == "approved" else reason}')
    return Response({'id': pk, 'status': status})


@api_view(['POST'])
def block_user(request, pk, action):
    if action not in ['block', 'unblock']: raise ValidationError('Неизвестное действие.')
    services.require_role(request.user, 'admin')
    with transaction.atomic():
        user = get_object_or_404(User.objects.select_for_update().select_related('role'), pk=pk)
        if user.role.name == 'admin' or user.id == request.user.id: raise PermissionDenied('Из интерфейса нельзя блокировать администратора.')
        user.is_blocked = action == 'block'; user.save(update_fields=['is_blocked'])
        services.audit(request.user, 'user_' + action, user_id=user.id)
    return Response({'ok': True})


@api_view(['POST', 'DELETE'])
def categories(request, pk=None):
    services.require_role(request.user, 'admin')
    with transaction.atomic():
        if request.method == 'DELETE':
            category = get_object_or_404(Category, pk=pk)
            if Course.objects.filter(category=category).exists(): raise Conflict('Категория используется курсами.')
            name = category.name; category.delete(); services.audit(request.user, 'category_deleted', name=name)
        else:
            from rest_framework import serializers
            name = serializers.CharField(max_length=100).run_validation(request.data.get('name'))
            if Category.objects.filter(name__iexact=name).exists(): raise Conflict('Такая категория уже есть.')
            category = Category.objects.create(name=name); services.audit(request.user, 'category_created', name=name)
    return Response({'ok': True})


@api_view(['POST'])
def notification_read(request, pk):
    notification = get_object_or_404(Notification, pk=pk, user=request.user)
    notification.is_read = True; notification.save(update_fields=['is_read'])
    return Response({'ok': True})


@api_view(['GET'])
@permission_classes([AllowAny])
def dictionary(request):
    return Response({'categories': list(Category.objects.order_by('id').values('id', 'name')),
        'cities': list(City.objects.order_by('id').values('id', 'name')),
        'languages': list(Language.objects.order_by('id').values('id', 'name'))})
