from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.hashers import check_password, make_password
from django.conf import settings
from django.core.mail import send_mail
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import connection, transaction, IntegrityError
from django.db.models import Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.utils import timezone
from datetime import timedelta
import base64
import binascii
import json
import logging
import secrets
import stripe
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from rest_framework.decorators import api_view, authentication_classes, parser_classes, permission_classes, throttle_classes
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from django.http import HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from . import billing, google_auth, selectors, services, trial_spreadsheets
from .errors import Conflict
from .models import (Application, Category, Center, CenterPhoto, City, Cohort, Course, EmailCode, Language, Notification,
    Review, Role, StudentAvatar, Teacher, TrialRegistration, TrialTest, User)
from .serializers import (ApplicationSerializer, CohortSerializer, ContactSerializer, CourseSerializer,
    EmailCodeSerializer, LoginSerializer, PasswordResetSerializer, ProfileSerializer, RegisterSerializer, ReviewSerializer, TeacherSerializer, TrialOutcomeSerializer, TrialResultFormatSerializer, TrialSerializer, validated)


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


@api_view(['POST'])
def admin_switch_role(request):
    if (not request.user.is_authenticated or request.user.is_blocked
            or request.user.role.name != 'admin'):
        raise PermissionDenied('Переключатель доступен только аккаунту администратора.')
    role_name = request.data.get('role')
    if role_name not in {'admin', 'center', 'student'}:
        raise ValidationError({'role': ['Некорректный режим кабинета.']})
    center = Center.objects.filter(owner=request.user, name='Демо-центр администратора').first()
    if role_name in {'center', 'student'} and not center:
        raise PermissionDenied('Для демо-администратора ещё не подготовлен кабинет центра.')
    if role_name in {'center', 'student'} and not request.session.get('admin_workspace_demo', False):
        raise PermissionDenied('Этот режим доступен только в специально подготовленном демо-аккаунте администратора.')
    request.session['admin_workspace_role'] = role_name
    services.audit(request.user, 'admin_workspace_switched', role=role_name)
    return Response({'role': role_name})


@ensure_csrf_cookie
@api_view(['GET'])
@permission_classes([AllowAny])
def bootstrap(request):
    get_token(request)
    if request.user.is_authenticated:
        if request.user.role.name == 'admin':
            active = request.session.get('admin_workspace_role', 'admin')
            if active not in {'admin', 'center', 'student'}:
                active = 'admin'
            if active in {'center', 'student'} and not Center.objects.filter(owner=request.user, name='Демо-центр администратора').exists():
                active = 'admin'
            if active in {'center', 'student'} and not request.session.get('admin_workspace_demo', False):
                active = 'admin'
        else:
            # Ordinary users always keep the role stored on their own account.
            active = request.user.role.name
        request.user._workspace_role = active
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
    request.session['admin_workspace_role'] = 'admin'
    request.session['admin_workspace_demo'] = bool(Center.objects.filter(owner=user, name='Демо-центр администратора').exists())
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
    request.session['admin_workspace_role'] = 'admin'
    request.session['admin_workspace_demo'] = bool(Center.objects.filter(owner=user, name='Демо-центр администратора').exists())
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
    request.session['admin_workspace_role'] = 'admin'
    request.session['admin_workspace_demo'] = bool(Center.objects.filter(owner=user, name='Демо-центр администратора').exists())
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
        active_role = getattr(u, '_workspace_role', u.role.name) if u.role.name == 'admin' else u.role.name
        if active_role == 'center':
            center = services.own_center(u)
            center.name = data['name']; center.phone = data['phone']; center.city = u.city
            center.address = data.get('address', center.address); center.description = data.get('description', center.description)
            center.training_description = data.get('training_description', center.training_description)
            for field in ('website_url', 'instagram_url', 'tiktok_url', 'facebook_url'):
                if field in data:
                    setattr(center, field, data[field])
            center.save()
        services.audit(u, 'profile_updated')
    return Response(selectors.profile(u))


def _jpeg_payload(request):
    encoded = request.data.get('image')
    if not isinstance(encoded, str) or len(encoded) > 560000:
        raise ValidationError('Выберите фотографию JPEG размером до 410 КБ после сжатия.')
    try:
        image = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValidationError('Не удалось прочитать фотографию.')
    if not (image.startswith(b'\xff\xd8\xff') and image.endswith(b'\xff\xd9')):
        raise ValidationError('Не удалось прочитать фотографию JPEG.')
    return image


def _photo_response(image):
    return HttpResponse(bytes(image), content_type='image/jpeg',
        headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@api_view(['GET', 'POST', 'DELETE'])
def student_avatar(request):
    services.require_role(request.user, 'student')
    if request.method == 'GET':
        return _photo_response(get_object_or_404(StudentAvatar, user=request.user).image)
    if request.method == 'DELETE':
        StudentAvatar.objects.filter(user=request.user).delete()
    else:
        StudentAvatar.objects.update_or_create(user=request.user, defaults={'image': _jpeg_payload(request)})
    return Response({'ok': True})


@api_view(['POST'])
def center_photo_upload(request):
    center = services.own_center(request.user)
    kind = request.data.get('kind', 'general')
    kinds = dict(CenterPhoto.KINDS)
    if not isinstance(kind, str) or kind not in kinds:
        raise ValidationError('Выберите раздел для фотографии.')
    caption = request.data.get('caption')
    if caption is not None and (not isinstance(caption, str) or len(caption.strip()) > 120):
        raise ValidationError('Подпись к фотографии должна быть не длиннее 120 символов.')
    caption = (caption or '').strip() or kinds[kind]
    image = _jpeg_payload(request)
    with transaction.atomic():
        center = Center.objects.select_for_update().get(pk=center.pk)
        if kind == 'profile':
            center.photos.filter(kind='profile').delete()
        elif center.photos.exclude(kind='profile').count() >= 60:
            raise Conflict('Галерея заполнена. Удалите фотографию, чтобы добавить новую.')
        photo = center.photos.create(image=image, caption=caption, kind=kind)
    return Response({'id': photo.pk}, status=201)


@api_view(['GET'])
@permission_classes([AllowAny])
def center_photo(request, pk):
    visible = Q(center__verification_status='approved')
    if request.user.is_authenticated and not request.user.is_blocked:
        visible |= Q(center__owner=request.user)
        if request.user.role.name == 'admin' and getattr(request.user, '_workspace_role', 'admin') == 'admin':
            visible = Q()
    return _photo_response(get_object_or_404(CenterPhoto.objects.filter(visible), pk=pk).image)


@api_view(['DELETE'])
def center_photo_delete(request, pk):
    center = services.own_center(request.user)
    get_object_or_404(center.photos, pk=pk).delete()
    return Response({'ok': True})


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
def application_cash_payment(request, pk):
    payment = services.record_cash_payment(request.user, pk, request.data.get('purpose'))
    return Response({'id': payment.id, 'amount': str(payment.amount), 'status': payment.status}, status=201)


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
        course.title = data['title']; course.description = data['description']; course.program = data['program']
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
        t = TrialTest.objects.create(center=center, title=data['title'],
            subject=data['subject'] if data['result_format'] == 'subject' else '', result_format=data['result_format'],
            description=data['description'], starts_at=data['starts_at'], duration_minutes=data['duration'],
            capacity=data['capacity'], address=data['address'], price=data['price'])
        services.audit(request.user, 'trial_created', trial_id=t.id)
    return Response({'id': t.id}, status=201)


@api_view(['POST'])
def trial_register(request, pk):
    trial = get_object_or_404(TrialTest, pk=pk)
    if trial.price > 0 and not billing.payments_enabled():
        raise billing.PaymentsUnavailable()
    r, created = services.register_trial(request.user, pk, validated(ContactSerializer, request.data))
    checkout_url = billing.start_trial_checkout(request.user, r.id) if trial.price > 0 and r.status == 'pending_payment' else None
    r.refresh_from_db(fields=['status'])
    return Response({'id': r.id, 'status': r.status, 'checkout_url': checkout_url}, status=201 if created else 200)


@api_view(['POST'])
def trial_registration_checkout(request, pk):
    services.require_role(request.user, 'student')
    registration = get_object_or_404(TrialRegistration.objects.select_related('trial_test'), pk=pk, student=request.user)
    if registration.trial_test.price <= 0:
        raise Conflict('Для бесплатного теста оплата не требуется.')
    url = billing.start_trial_checkout(request.user, registration.id)
    return Response({'url': url} if url else {'status': 'registered'})


@api_view(['POST'])
def trial_registration_payment_status(request, pk):
    services.require_role(request.user, 'student')
    status = billing.refresh_trial_payment_status(request.user, pk)
    return Response({'status': status})


@api_view(['POST'])
def trial_cancel(request, pk):
    r = services.cancel_trial(request.user, pk)
    return Response({'id': r.id, 'status': r.status})


@api_view(['GET'])
def center_trial_participants(request, pk):
    center = services.own_center(request.user)
    trial = get_object_or_404(TrialTest, pk=pk, center=center)
    participants = trial.registrations.filter(status__in=TrialRegistration.CONFIRMED_STATUSES).order_by('contact_name', 'pk')
    return Response({'closed': timezone.now() >= trial.ends_at,
        'participants': [{**selectors.trial_result(r), 'name': r.contact_name} for r in participants]})


@api_view(['PATCH'])
def center_trial_result_format(request, pk):
    data = validated(TrialResultFormatSerializer, request.data)
    trial = services.set_trial_result_format(request.user, pk, data)
    return Response({'id': trial.id, 'resultFormat': trial.result_format, 'subject': trial.subject})


@api_view(['POST'])
def center_trial_outcome(request, pk, registration_id):
    data = validated(TrialOutcomeSerializer, request.data)
    registration = services.record_trial_outcome(request.user, pk, registration_id, data)
    return Response(selectors.trial_result(registration))


@api_view(['GET', 'POST'])
@parser_classes([MultiPartParser])
def center_trial_results_file(request, pk):
    if request.method == 'GET':
        workbook = trial_spreadsheets.export_results(request.user, pk)
        return FileResponse(workbook, as_attachment=True, filename=f'test-{pk}-results.xlsx',
                            content_type=trial_spreadsheets.XLSX_MIME)
    upload = request.FILES.get('file')
    if not upload:
        raise ValidationError('Выберите заполненный файл Excel.')
    return Response(trial_spreadsheets.import_results(request.user, pk, upload))


@api_view(['GET'])
def student_trial_results(request):
    services.require_role(request.user, 'student')
    registrations = TrialRegistration.objects.filter(
        student=request.user, status__in=TrialRegistration.CONFIRMED_STATUSES)
    return Response({'outcomes': [selectors.trial_result(r) for r in registrations]})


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
        if status == 'approved' and kind == 'centers':
            for cohort in Cohort.objects.filter(center=target, course__moderation_status='approved').select_related('course', 'center'):
                services.notify_favoriters(cohort)
        elif status == 'approved' and kind == 'courses':
            for cohort in target.cohorts.select_related('course', 'center'):
                services.notify_favoriters(cohort)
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


@api_view(['POST'])
def notifications_read_all(request):
    count = Notification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    return Response({'ok': True, 'count': count})


@api_view(['POST'])
def favorite_set(request):
    kind = request.data.get('kind')
    object_id = request.data.get('id')
    saved = request.data.get('saved')
    if not isinstance(object_id, int) or isinstance(object_id, bool) or not isinstance(saved, bool):
        raise ValidationError({'detail': 'Укажите объект избранного и новое состояние.'})
    target = services.set_favorite(request.user, kind, object_id, saved)
    return Response({'ok': True, 'id': target.pk, 'saved': saved})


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


@api_view(['POST'])
def application_payment_status(request, pk):
    services.require_role(request.user, 'student')
    return Response(billing.refresh_application_payment_status(request.user, pk))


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
