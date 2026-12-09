"""Sign-in with Google. Runs offline: ID tokens are signed with a local RSA key whose
public half replaces Google's published certificates; the token endpoint is faked."""
import time
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from google.auth import crypt, jwt

from core.models import (Application, Category, Center, City, Cohort, Course, Language, Role, SocialAccount,
    Teacher, User)

CLIENT_ID = 'test-client-id.apps.googleusercontent.com'
PASSWORD = 'Test-Only-Strong-2026!'
KID = 'test-key-1'


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private.decode(), public.decode()


GOOGLE_PRIVATE, GOOGLE_PUBLIC = _keypair()
ATTACKER_PRIVATE, _ = _keypair()


class FakeTokenResponse:
    def __init__(self, status_code, payload):
        self.status_code, self._payload = status_code, payload

    def json(self):
        return self._payload


@override_settings(GOOGLE_CLIENT_ID=CLIENT_ID, GOOGLE_CLIENT_SECRET='test-secret-not-real',
                   GOOGLE_REDIRECT_URI='http://localhost:8088/api/v1/auth/google/callback/')
class GoogleAuthTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.roles = {name: Role.objects.create(name=name) for name in ['student', 'center', 'admin']}
        cls.city = City.objects.create(name='Бишкек')
        cls.gmail_user = cls.make_user('existing.student@gmail.com', 'student')
        cls.other_domain_user = cls.make_user('student@school.kg', 'student')
        cls.admin = cls.make_user('boss.admin@gmail.com', 'admin')
        cls.blocked = cls.make_user('blocked.user@gmail.com', 'student', is_blocked=True)
        owner = cls.make_user('center.owner@test.local', 'center')
        center = Center.objects.create(owner=owner, city=cls.city, name='Центр', address='Адрес', phone='+996555000111', verification_status='approved')
        teacher = Teacher.objects.create(center=center, full_name='Преподаватель')
        course = Course.objects.create(center=center, category=Category.objects.create(name='Математика'), title='Курс',
                                       description='Описание', moderation_status='approved')
        cohort = Cohort.objects.create(course=course, center=center, teacher=teacher, name='Группа',
            start_date=timezone.localdate() + timedelta(days=7), end_date=timezone.localdate() + timedelta(days=60),
            price=1000, capacity=10, learning_format='offline', language=Language.objects.create(name='Русский'))
        Application.objects.create(student=cls.gmail_user, cohort=cohort, contact_name='Чужая заявка',
                                   contact_phone='+996555000222', price_snapshot=1000)

    @classmethod
    def make_user(cls, email, role, **extra):
        return User.objects.create_user(email, PASSWORD, full_name='Тестовый пользователь', phone='+996555123456',
                                        role=cls.roles[role], city=cls.city, **extra)

    def setUp(self):
        cache.clear()  # throttle counters
        self.client = Client(enforce_csrf_checks=True)

    # helpers -----------------------------------------------------------------
    def csrf(self):
        self.client.get('/api/v1/auth/csrf/')
        return self.client.cookies['csrftoken'].value

    def begin(self, intent='login', role='student'):
        response = self.client.post('/api/v1/auth/google/start/', {'intent': intent, 'role': role},
                                    content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
        self.assertEqual(response.status_code, 200, response.content)
        query = parse_qs(urlparse(response.json()['url']).query)
        return query['state'][0], query['nonce'][0]

    def id_token(self, nonce, key=GOOGLE_PRIVATE, **overrides):
        now = int(time.time())
        claims = {'iss': 'https://accounts.google.com', 'aud': CLIENT_ID, 'azp': CLIENT_ID, 'sub': '100000000000000000001',
                  'email': 'new.student@gmail.com', 'email_verified': True, 'name': 'Айбек Тестов',
                  'iat': now, 'exp': now + 3600, 'nonce': nonce}
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(crypt.RSASigner.from_string(key, KID), claims).decode()

    def callback(self, params, token=None, token_status=200):
        payload = {'id_token': token, 'access_token': 'ya29.access-token-never-stored', 'expires_in': 3599} if token else {}
        with patch('core.google_auth.requests.post', return_value=FakeTokenResponse(token_status, payload)) as post, \
                patch('google.oauth2.id_token._fetch_certs', return_value={KID: GOOGLE_PUBLIC}):
            response = self.client.get('/api/v1/auth/google/callback/', params)
        self.last_post = post
        return response

    def google_login(self, intent='login', role='student', key=GOOGLE_PRIVATE, **claims):
        state, nonce = self.begin(intent, role)
        return self.callback({'state': state, 'code': '4/test-code'}, self.id_token(nonce, key=key, **claims))

    def assert_rejected(self, response, code):
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/?auth=google-' + code)
        self.assertEqual(self.client.get('/api/v1/me/').status_code, 403)

    # start ---------------------------------------------------------------------
    def test_start_builds_pkce_url_and_requires_csrf(self):
        response = self.client.post('/api/v1/auth/google/start/', {'intent': 'login'}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        token = self.csrf()
        url = self.client.post('/api/v1/auth/google/start/', {'intent': 'login'}, content_type='application/json',
                               HTTP_X_CSRFTOKEN=token).json()['url']
        query = parse_qs(urlparse(url).query)
        self.assertTrue(url.startswith('https://accounts.google.com/o/oauth2/v2/auth?'))
        self.assertEqual(query['client_id'], [CLIENT_ID])
        self.assertEqual(query['code_challenge_method'], ['S256'])
        self.assertEqual(query['scope'], ['openid email profile'])
        self.assertGreaterEqual(len(query['state'][0]), 40)
        self.assertGreaterEqual(len(query['nonce'][0]), 40)
        self.assertNotIn('client_secret', url)
        self.assertNotIn('test-secret-not-real', url)

    def test_start_rejects_unknown_role_and_reports_disabled(self):
        token = self.csrf()
        bad = self.client.post('/api/v1/auth/google/start/', {'intent': 'register', 'role': 'admin'},
                               content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(bad.status_code, 400)
        with self.settings(GOOGLE_CLIENT_SECRET=''):
            off = self.client.post('/api/v1/auth/google/start/', {'intent': 'login'}, content_type='application/json',
                                   HTTP_X_CSRFTOKEN=token)
            self.assertEqual(off.status_code, 503)
            self.assertFalse(self.client.get('/api/v1/bootstrap/').json()['data']['googleAuth'])
        self.assertTrue(self.client.get('/api/v1/bootstrap/').json()['data']['googleAuth'])

    # sign-up and sign-in -------------------------------------------------------
    def test_new_user_is_created_signed_in_and_linked_by_sub(self):
        users_before = User.objects.count()
        response = self.google_login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/?auth=google-ok#/dashboard/student/overview')
        user = User.objects.get(email='new.student@gmail.com')
        self.assertEqual(User.objects.count(), users_before + 1)
        self.assertEqual((user.role.name, user.full_name, user.email_verified), ('student', 'Айбек Тестов', True))
        self.assertFalse(user.has_usable_password())
        self.assertEqual(SocialAccount.objects.get(user=user).subject, '100000000000000000001')
        me = self.client.get('/api/v1/me/')
        self.assertEqual((me.status_code, me.json()['email']), (200, 'new.student@gmail.com'))
        # the token exchange used PKCE and the server-side secret
        sent = self.last_post.call_args.kwargs['data']
        self.assertEqual(sent['client_secret'], 'test-secret-not-real')
        self.assertGreaterEqual(len(sent['code_verifier']), 43)

    def test_register_as_center_creates_center_profile(self):
        response = self.google_login('register', 'center', sub='center-sub', email='new.center@gmail.com', name='Центр Google')
        self.assertEqual(response['Location'], '/?auth=google-ok#/dashboard/center/profile')
        user = User.objects.get(email='new.center@gmail.com')
        self.assertEqual(user.role.name, 'center')
        self.assertEqual(Center.objects.get(owner=user).verification_status, 'pending')

    def test_login_page_never_grants_center_role(self):
        self.google_login('login', 'center', sub='sneaky', email='sneaky@gmail.com')
        self.assertEqual(User.objects.get(email='sneaky@gmail.com').role.name, 'student')

    def test_repeat_sign_in_reuses_account_without_duplicates(self):
        self.google_login()
        self.client.post('/api/v1/auth/logout/', {}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
        count = User.objects.count()
        # same Google account even after the user changed the Gmail address: matched by sub
        response = self.google_login(email='renamed.student@gmail.com')
        self.assertEqual(response['Location'], '/?auth=google-ok#/dashboard/student/overview')
        self.assertEqual(User.objects.count(), count)
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(self.client.get('/api/v1/me/').json()['email'], 'new.student@gmail.com')

    def test_existing_gmail_account_is_linked_safely(self):
        response = self.google_login(sub='existing-sub', email='Existing.Student@gmail.com')
        self.assertEqual(response['Location'], '/?auth=google-ok#/dashboard/student/overview')
        link = SocialAccount.objects.get(subject='existing-sub')
        self.assertEqual(link.user_id, self.gmail_user.id)
        self.assertEqual(User.objects.filter(email__iexact='existing.student@gmail.com').count(), 1)
        self.gmail_user.refresh_from_db()
        self.assertTrue(self.gmail_user.check_password(PASSWORD))  # password sign-in keeps working

    def test_linking_requires_google_authoritative_email(self):
        self.assert_rejected(self.google_login(sub='school-sub', email='student@school.kg'), 'use-password')
        self.assertFalse(SocialAccount.objects.exists())
        response = self.google_login(sub='school-sub', email='student@school.kg', hd='school.kg')
        self.assertEqual(response['Location'], '/?auth=google-ok#/dashboard/student/overview')
        self.assertEqual(SocialAccount.objects.get().user_id, self.other_domain_user.id)

    def test_admin_account_is_never_linked_automatically(self):
        self.assert_rejected(self.google_login(sub='admin-sub', email='boss.admin@gmail.com'), 'use-password')
        self.assertFalse(SocialAccount.objects.exists())

    def test_account_linked_to_other_google_identity_is_not_taken_over(self):
        SocialAccount.objects.create(user=self.gmail_user, provider='google', subject='original-sub')
        self.assert_rejected(self.google_login(sub='attacker-sub', email='existing.student@gmail.com'), 'conflict')
        self.assertEqual(SocialAccount.objects.count(), 1)

    def test_blocked_user_cannot_sign_in(self):
        self.assert_rejected(self.google_login(sub='blocked-sub', email='blocked.user@gmail.com'), 'blocked')
        SocialAccount.objects.create(user=self.blocked, provider='google', subject='blocked-linked')
        self.assert_rejected(self.google_login(sub='blocked-linked', email='blocked.user@gmail.com'), 'blocked')

    def test_unverified_email_is_rejected(self):
        self.assert_rejected(self.google_login(email_verified=False), 'unverified')
        self.assert_rejected(self.google_login(email=None), 'unverified')
        self.assertFalse(User.objects.filter(email='new.student@gmail.com').exists())

    # token validation ----------------------------------------------------------
    def test_token_signed_by_another_key_is_rejected(self):
        self.assert_rejected(self.google_login(key=ATTACKER_PRIVATE), 'error')
        self.assertFalse(User.objects.filter(email='new.student@gmail.com').exists())

    def test_wrong_audience_is_rejected(self):
        self.assert_rejected(self.google_login(aud='someone-else.apps.googleusercontent.com'), 'error')
        self.assert_rejected(self.google_login(azp='someone-else.apps.googleusercontent.com'), 'error')

    def test_wrong_issuer_and_expired_token_are_rejected(self):
        self.assert_rejected(self.google_login(iss='https://evil.example.com'), 'error')
        past = int(time.time()) - 7200
        self.assert_rejected(self.google_login(iat=past, exp=past + 3600), 'error')

    def test_nonce_from_another_attempt_is_rejected(self):
        state, _ = self.begin()
        self.assert_rejected(self.callback({'state': state, 'code': '4/x'}, self.id_token('nonce-of-another-attempt')), 'error')

    def test_state_mismatch_and_replayed_callback_are_rejected(self):
        state, nonce = self.begin()
        token = self.id_token(nonce)
        self.assert_rejected(self.callback({'state': 'forged-state', 'code': '4/x'}, token), 'error')
        # the failed attempt consumed the flow: even the right state is now unusable
        self.assert_rejected(self.callback({'state': state, 'code': '4/x'}, token), 'expired')
        state, nonce = self.begin()
        token = self.id_token(nonce)
        self.assertEqual(self.callback({'state': state, 'code': '4/x'}, token)['Location'], '/?auth=google-ok#/dashboard/student/overview')
        self.client.post('/api/v1/auth/logout/', {}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
        self.assert_rejected(self.callback({'state': state, 'code': '4/x'}, token), 'expired')

    def test_callback_without_started_flow_is_rejected(self):
        self.assert_rejected(self.callback({'state': 'x', 'code': '4/x'}, 'not-a-token'), 'expired')

    def test_expired_flow_is_rejected(self):
        state, nonce = self.begin()
        with patch('core.google_auth.time.time', return_value=time.time() + 601):
            self.assert_rejected(self.callback({'state': state, 'code': '4/x'}, self.id_token(nonce)), 'expired')

    # Google-side errors ----------------------------------------------------------
    def test_user_cancelled_on_google(self):
        state, _ = self.begin()
        self.assert_rejected(self.callback({'state': state, 'error': 'access_denied'}), 'cancelled')

    def test_google_errors_are_reported_without_details(self):
        state, _ = self.begin()
        self.assert_rejected(self.callback({'state': state, 'error': 'server_error'}), 'error')
        state, nonce = self.begin()
        self.assert_rejected(self.callback({'state': state, 'code': '4/x'}, self.id_token(nonce), token_status=400), 'error')
        state, _ = self.begin()
        self.assert_rejected(self.callback({'state': state, 'code': '4/x'}), 'error')  # no id_token returned

    def test_tokens_and_codes_are_not_logged(self):
        state, nonce = self.begin()
        token = self.id_token(nonce, aud='wrong-audience')
        with self.assertLogs('core.google_auth', level='DEBUG') as logs, self.assertLogs('core.views', level='INFO') as view_logs:
            import logging
            logging.getLogger('core.google_auth').debug('marker')
            self.callback({'state': state, 'code': '4/secret-code'}, token)
        text = '\n'.join(logs.output + view_logs.output)
        for secret in (token, '4/secret-code', 'test-secret-not-real', 'ya29', state, nonce):
            self.assertNotIn(secret, text)

    # sessions and data isolation ------------------------------------------------
    def test_session_cookie_is_http_only_rotated_and_ended_by_logout(self):
        anonymous = self.client.get('/api/v1/auth/csrf/').cookies.get('sessionid')
        state, nonce = self.begin()
        before = self.client.cookies['sessionid'].value
        response = self.callback({'state': state, 'code': '4/x'}, self.id_token(nonce))
        cookie = response.cookies['sessionid']
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Lax')
        self.assertNotEqual(cookie.value, before)  # session id rotated on sign-in (fixation)
        self.assertIsNone(anonymous)
        self.assertEqual(self.client.get('/api/v1/me/').status_code, 200)
        self.assertEqual(self.client.post('/api/v1/auth/logout/', {}, content_type='application/json',
                                          HTTP_X_CSRFTOKEN=self.csrf()).status_code, 200)
        self.assertEqual(self.client.get('/api/v1/me/').status_code, 403)

    def test_password_login_still_works_and_google_only_user_has_no_password(self):
        token = self.csrf()
        ok = self.client.post('/api/v1/auth/login/', {'email': self.gmail_user.email, 'password': PASSWORD},
                              content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(ok.status_code, 200)
        self.client.post('/api/v1/auth/logout/', {}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
        self.google_login()
        self.client.post('/api/v1/auth/logout/', {}, content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
        for guess in ('', 'None', '!'):
            denied = self.client.post('/api/v1/auth/login/', {'email': 'new.student@gmail.com', 'password': guess or 'x'},
                                      content_type='application/json', HTTP_X_CSRFTOKEN=self.csrf())
            self.assertEqual(denied.status_code, 403)

    def test_google_user_sees_only_own_data(self):
        self.google_login()
        me = User.objects.get(email='new.student@gmail.com')
        data = self.client.get('/api/v1/bootstrap/').json()
        self.assertEqual(data['session']['userId'], me.id)
        self.assertEqual([u['id'] for u in data['data']['users']], [me.id])
        self.assertEqual(data['data']['applications'], [])
        self.assertNotIn('social_accounts', str(data).lower())
        self.assertNotIn('100000000000000000001', str(data))
        # another user's application cannot be cancelled by the Google user
        foreign = Application.objects.get(student=self.gmail_user)
        response = self.client.post(f'/api/v1/applications/{foreign.id}/cancel/', {}, content_type='application/json',
                                    HTTP_X_CSRFTOKEN=self.csrf())
        self.assertIn(response.status_code, (403, 404))
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, 'pending')
