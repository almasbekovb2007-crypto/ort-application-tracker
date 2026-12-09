from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.hashers import check_password, make_password
from django.conf import settings
from django.core.mail import send_mail
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, transaction, IntegrityError
from django.db.models import Q
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from datetime import timedelta
import json
import logging
import secrets
import stripe
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from django.http import HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from . import billing, google_auth, selectors, services
from .errors import Conflict
from .models import (Application, Category, Center, City, Cohort, Course, EmailCode, Language, Notification,
    Review, Role, Teacher, TrialRegistration, TrialTest, User)
from .serializers import (ApplicationSerializer, CohortSerializer, ContactSerializer, CourseSerializer,
    EmailCodeSerializer, LoginSerializer, PasswordResetSerializer, ProfileSerializer, RegisterSerializer, ReviewSerializer, TeacherSerializer, TrialSerializer, validated)


class LoginThrottle(AnonRateThrottle): scope = 'login'
class RegisterThrottle(AnonRateThrottle): scope = 'register'
class EmailCodeThrottle(AnonRateThrottle): scope = 'email_code'
class PasswordChangeThrottle(UserRateThrottle): scope = 'password_change'
class BillingThrottle(UserRateThrottle): scope = 'billing'
class GoogleStartThrottle(AnonRateThrottle): scope = 'google_start'


logger = logging.getLogger('core.views')


def send_branded_code(email, code, purpose):
    reset = purpose == 'reset'
    subject = 'Багыт — код восстановления пароля' if reset else 'Багыт — подтвердите электронную почту'
    title = 'Восстановление пароля' if reset else 'Добро пожаловать в Багыт!'
    action = 'Введите его на странице восстановления пароля. Если вы не запрашивали восстановление, просто проигнорируйте письмо.' if reset else 'Введите этот код в окне регистрации, чтобы подтвердить электронную почту и активировать аккаунт.'
    body = f'''<!doctype html><html lang="ru"><body style="margin:0;background:#f3f5ef;font-family:Arial,sans-serif;color:#24352d"><div style="max-width:560px;margin:32px auto;background:#fff;border-radius:20px;overflow:hidden"><div style="padding:28px 36px;background:#315b45;color:#fff;font-size:24px;font-weight:bold">Багыт <span style="font-size:13px;font-weight:normal">· подготовка к ОРТ</span></div><div style="padding:34px 36px"><p style="color:#63826b;font-size:12px;letter-spacing:2px">ВАШ СЛЕДУЮЩИЙ ШАГ К ОРТ</p><h1 style="font-size:26px">{title}</h1><p style="line-height:1.6">{action}</p><div style="margin:28px 0;padding:20px;background:#f3f5ef;border-radius:12px;text-align:center;font-size:34px;letter-spacing:9px;font-weight:bold;color:#315b45">{code}</div><p style="color:#68746e;font-size:13px;line-height:1.6">Код действует 10 минут. Никому не сообщайте его. Команда Багыт</p></div></div></body></html>'''
    send_mail(subject, '', settings.DEFAULT_FROM_EMAIL, [email], html_message=body, fail_silently=False)


def issue_email_code(email, purpose, payload=None):
    code = f'{secrets.randbelow(1_000_000):06d}'
    stored_payload = dict(payload) if payload else {}
    if stored_payload:
        stored_payload['password'] = make_password(stored_payload['password'])
    record = EmailCode.objects.create(email=email, purpose=purpose, code_hash=make_password(code), payload=stored_payload)
    try:
        send_branded_code(email, code, purpose)
    except Exception:
        record.delete()
        raise
    EmailCode.objects.filter(email=email, purpose=purpose).exclude(pk=record.pk).delete()


def verify_email_code(email, purpose, code, expired_message, attempts_message):
    record = EmailCode.objects.filter(email=email, purpose=purpose).order_by('-created_at').first()
    if not record or record.created_at < timezone.now() - timedelta(minutes=10):
        raise ValidationError({'code': [expired_message]})
    if record.attempts >= 5:
        record.delete()
        raise ValidationError({'code': [attempts_message]})
    if not check_password(code, record.code_hash):
        record.attempts += 1
        record.save(update_fields=['attempts'])
        raise ValidationError({'code': ['Неверный код. Проверьте письмо и попробуйте ещё раз.']})
    return record


def csrf_failure(request, reason=''):
    return JsonResponse({'error': {'message': 'Проверка безопасности не пройдена. Обновите страницу и повторите действие.'}}, status=403)


@api_view(['GET'])
@permission_classes([AllowAny])
def health(request):
    with connection.cursor() as cursor: cursor.execute('SELECT 1')
    return Response({'status': 'ok', 'payments_enabled': billing.payments_enabled()})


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
    if not user.email_verified: raise PermissionDenied('Подтвердите электронную почту по коду из письма, отправленного при регистрации.')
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
    email = data['email'].lower()
    if User.objects.filter(email__iexact=email).exists(): raise Conflict('Такая почта уже зарегистрирована.')
    try: issue_email_code(email, 'verify', {key: data[key] for key in ['name', 'phone', 'password', 'role']})
    except Exception: raise ValidationError({'email': ['Не удалось отправить письмо. Попробуйте позже.']})
    return Response({'verification_required': True, 'email': email}, status=202)


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([EmailCodeThrottle])
def auth_verify_email(request):
    SessionAuthentication().enforce_csrf(request)
    data = validated(EmailCodeSerializer, request.data)
    record = EmailCode.objects.filter(email=data['email'].lower(), purpose='verify').order_by('-created_at').first()
    if not record or record.created_at < timezone.now() - timedelta(minutes=10): raise ValidationError({'code': ['Код истёк или не найден. Начните регистрацию заново.']})
    if record.attempts >= 5: record.delete(); raise ValidationError({'code': ['Превышено число попыток. Начните регистрацию заново.']})
    if not check_password(data['code'], record.code_hash):
        record.attempts += 1; record.save(update_fields=['attempts'])
        raise ValidationError({'code': ['Неверный код. Проверьте письмо и попробуйте ещё раз.']})
    payload = dict(record.payload)
    staged_password_hash = payload.pop('password', '')
    raw_password = request.data.get('password', '')
    if not isinstance(raw_password, str) or not check_password(raw_password, staged_password_hash):
        raise ValidationError({'code': ['Заявка на регистрацию устарела. Повторите регистрацию.']})
    payload['password'] = raw_password
    try:
        with transaction.atomic():
            role = Role.objects.get(name=payload['role'])
            city = City.objects.order_by('id').first()
            if not city: raise Conflict('Справочник городов пока не настроен.')
            user = User.objects.create_user(email=record.email, password=payload['password'], full_name=payload['name'], phone=payload['phone'], role=role, city=city, email_verified=True)
            if role.name == 'center':
                Center.objects.create(owner=user, city=city, name=payload['name'], address='Укажите адрес центра', phone=payload['phone'], description='Заполните профиль центра.', mark=payload['name'][0])
            services.audit(user, 'registered', role=role.name)
            billing.queue_customer(user)
    except IntegrityError:
        record.delete()
        raise Conflict('Пользователь с такой почтой уже существует.')
    record.delete()
    billing.create_customer_after_registration(user)
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    return Response({'user': selectors.profile(user)}, status=201)


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([EmailCodeThrottle])
def auth_password_reset_request(request):
    SessionAuthentication().enforce_csrf(request)
    email = str(request.data.get('email', '')).strip().lower()
    if len(email) > 254: raise ValidationError({'email': ['Укажите корректную почту.']})
    from django.core.validators import validate_email
    try: validate_email(email)
    except DjangoValidationError: raise ValidationError({'email': ['Укажите корректную почту.']})
    user = User.objects.filter(email__iexact=email).first()
    if user and user.email_verified and not user.is_blocked:
        try: issue_email_code(user.email, 'reset')
        except Exception: raise ValidationError({'email': ['Не удалось отправить письмо. Попробуйте позже.']})
    return Response({'ok': True, 'email': email})


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([EmailCodeThrottle])
def auth_password_reset_verify_code(request):
    SessionAuthentication().enforce_csrf(request)
    data = validated(EmailCodeSerializer, request.data)
    if not User.objects.filter(email__iexact=data['email']).exists():
        raise ValidationError({'code': ['Код истёк или не найден. Запросите новый код.']})
    verify_email_code(
        data['email'].lower(), 'reset', data['code'],
        'Код истёк или не найден. Запросите новый код.',
        'Превышено число попыток. Запросите новый код.',
    )
    return Response({'ok': True})


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([EmailCodeThrottle])
def auth_password_reset(request):
    SessionAuthentication().enforce_csrf(request)
    data = validated(PasswordResetSerializer, request.data)
    user = User.objects.filter(email__iexact=data['email']).first()
    if not user: raise ValidationError({'code': ['Код истёк или не найден. Запросите новый код.']})
    verify_email_code(
        data['email'].lower(), 'reset', data['code'],
        'Код истёк или не найден. Запросите новый код.',
        'Превышено число попыток. Запросите новый код.',
    )
    user.set_password(data['password']); user.save(update_fields=['password'])
    EmailCode.objects.filter(email=user.email, purpose='reset').delete()
    services.audit(user, 'password_reset')
    return Response({'ok': True})


@csrf_protect
@api_view(['POST'])
@permission_classes([AllowAny])
def auth_logout(request):
    SessionAuthentication().enforce_csrf(request)
    if request.user.is_authenticated: services.audit(request.user, 'logout')
    logout(request)
    return Response({'ok': True})


@csrf_protect
@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([GoogleStartThrottle])
def auth_google_start(request):
    """Begin sign-in/sign-up with Google; returns the URL the browser must open."""
    SessionAuthentication().enforce_csrf(request)
    if not google_auth.enabled():
        return Response({'error': {'message': 'Вход через Google пока не настроен.'}}, status=503)
    intent = request.data.get('intent') if isinstance(request.data.get('intent'), str) else 'login'
    role = request.data.get('role') if isinstance(request.data.get('role'), str) else 'student'
    if intent not in google_auth.INTENTS: raise ValidationError({'intent': ['Некорректный сценарий входа.']})
    if role not in google_auth.SIGNUP_ROLES: raise ValidationError({'role': ['Некорректная роль.']})
    return Response({'url': google_auth.start(request, intent, role)})


@never_cache
@require_GET
def auth_google_callback(request):
    """Google redirects here. Every outcome ends with a redirect back to the SPA."""
    try:
        flow = google_auth.consume_flow(request, request.GET.get('state', ''))
        error = request.GET.get('error')
        if error:
            raise google_auth.GoogleAuthError('cancelled' if error == 'access_denied' else 'error', 'google returned an error')
        token = google_auth.exchange_code(request.GET.get('code', ''), flow['verifier'])
        claims = google_auth.verify_id_token(token, flow['nonce'])
        user, created = google_auth.resolve_user(claims, flow)
    except google_auth.GoogleAuthError as rejection:
        logger.info('Google sign-in rejected: %s (%s)', rejection.code, rejection.detail)
        return HttpResponseRedirect('/?auth=google-' + rejection.code)
    except Exception:
        logger.exception('Google sign-in failed unexpectedly')
        return HttpResponseRedirect('/?auth=google-error')
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    services.audit(user, 'login', method='google')
    if created: billing.create_customer_after_registration(user)
    role = user.role.name
    page = 'profile' if created and role == 'center' else 'overview'
    return HttpResponseRedirect(f'/?auth=google-ok#/dashboard/{role}/{page}')


@api_view(['GET', 'PATCH'])
def me(request):
    if request.method == 'GET': return Response(selectors.profile(request.user))
    data = validated(ProfileSerializer, request.data)
    if data.get('email') and data['email'].lower() != request.user.email.lower():
        raise ValidationError({'email': ['Подтверждённую почту нельзя изменить в профиле.']})
    with transaction.atomic():
        u = request.user; u.full_name = data['name']; u.phone = data['phone']
        u.city = City.objects.get(name=data['city']); u.school_name = data.get('school', u.school_name); u.save()
        if u.role.name == 'center':
            center = services.own_center(u)
            center.name = data['name']; center.phone = data['phone']; center.city = u.city
            center.address = data.get('address', center.address); center.description = data.get('description', center.description)
            center.save()
        services.audit(u, 'profile_updated')
    return Response(selectors.profile(u))


@api_view(['POST'])
@throttle_classes([PasswordChangeThrottle])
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


@api_view(['POST'])
@throttle_classes([BillingThrottle])
def application_payment(request, pk):
    services.require_role(request.user, 'student')
    return Response({'url': billing.start_checkout(request.user, pk)}, status=201)


@api_view(['GET'])
def billing_cards(request):
    services.require_role(request.user, 'student')
    return Response(billing.cards_overview(request.user))


@api_view(['POST'])
@throttle_classes([BillingThrottle])
def billing_card_setup(request):
    services.require_role(request.user, 'student')
    return Response({'url': billing.start_card_setup(request.user)}, status=201)


@api_view(['DELETE'])
@throttle_classes([BillingThrottle])
def billing_card_delete(request, pk):
    services.require_role(request.user, 'student')
    billing.delete_card(request.user, pk)
    services.audit(request.user, 'card_detached', card_id=pk)
    return Response({'ok': True})


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """Stripe events. Only signature-verified events of the configured mode are processed."""
    try:
        environment = billing.current_environment()
    except billing.PaymentsUnavailable:
        return JsonResponse({'error': 'payments disabled'}, status=503)
    secret = settings.STRIPE_WEBHOOK_SECRET
    if not secret.startswith('whsec_'):
        logger.error('STRIPE_WEBHOOK_SECRET is not configured')
        return JsonResponse({'error': 'webhook not configured'}, status=503)
    signature = request.META.get('HTTP_STRIPE_SIGNATURE', '')
    try:
        stripe.Webhook.construct_event(request.body, signature, secret)
        event = json.loads(request.body)
    except (ValueError, stripe.SignatureVerificationError):
        return JsonResponse({'error': 'invalid signature'}, status=400)
    if not isinstance(event, dict) or event.get('object') != 'event' or bool(event.get('livemode')) != (environment == 'live'):
        logger.warning('Stripe event rejected: environment mismatch')
        return JsonResponse({'error': 'wrong environment'}, status=400)
    try:
        result = billing.handle_event(event, environment)
    except Exception:
        logger.exception('Stripe event %s (%s) failed; Stripe will retry', event.get('id'), event.get('type'))
        return JsonResponse({'error': 'processing failed'}, status=500)
    return JsonResponse({'received': True, 'result': result})
