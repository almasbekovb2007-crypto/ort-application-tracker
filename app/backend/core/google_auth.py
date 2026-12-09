"""Sign-in with Google: OAuth 2.0 Authorization Code flow with PKCE, state and nonce.

Security model
* The browser only ever sees Google's authorization URL and our callback redirect.
  The authorization code is exchanged server-to-server with the client secret and
  the PKCE verifier, so an intercepted code is useless on its own.
* `state` (CSRF for the redirect), `nonce` (binds the ID token to this attempt) and
  the PKCE verifier live in the server-side Django session, expire after 10 minutes
  and are consumed by the first callback, so a callback URL cannot be replayed.
* The ID token is verified with Google's official `google-auth` library: RS256
  signature against Google's published keys, `iss`, `aud` (= GOOGLE_CLIENT_ID) and
  `exp`. `nonce` and `azp` are checked here.
* Accounts are matched by the Google subject id (`sub`). An existing ORT account with
  the same email is linked only when Google is authoritative for that address and the
  account is not an administrator (see `resolve_user`).
* Google access/refresh tokens are dropped right after the exchange; codes, tokens and
  secrets are never written to logs.
"""
import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import billing, services
from .models import Center, City, Role, SocialAccount, User

logger = logging.getLogger('core.google_auth')

AUTHORIZATION_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
ISSUERS = ('accounts.google.com', 'https://accounts.google.com')
SESSION_KEY = 'google_oauth_flow'
FLOW_TTL_SECONDS = 600
CLOCK_SKEW_SECONDS = 10
INTENTS = ('login', 'register')
SIGNUP_ROLES = ('student', 'center')


class GoogleAuthError(Exception):
    """A rejected sign-in. `code` is a short, non-sensitive reason shown to the user."""

    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code = code
        self.detail = detail


def enabled():
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET and settings.GOOGLE_REDIRECT_URI)


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def start(request, intent, role):
    """Remember a new attempt in the session and return Google's authorization URL."""
    if intent not in INTENTS: intent = 'login'
    if role not in SIGNUP_ROLES or intent != 'register': role = 'student'
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    request.session[SESSION_KEY] = {'state': state, 'nonce': nonce, 'verifier': verifier,
        'intent': intent, 'role': role, 'created': int(time.time())}
    params = {
        'client_id': settings.GOOGLE_CLIENT_ID,
        'redirect_uri': settings.GOOGLE_REDIRECT_URI,
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state,
        'nonce': nonce,
        'code_challenge': _b64url(hashlib.sha256(verifier.encode('ascii')).digest()),
        'code_challenge_method': 'S256',
        'prompt': 'select_account',
        'access_type': 'online',
    }
    return AUTHORIZATION_URL + '?' + urlencode(params)


def consume_flow(request, state):
    """Pop the pending attempt (single use) and check `state` in constant time."""
    flow = request.session.pop(SESSION_KEY, None)
    if not isinstance(flow, dict) or not isinstance(state, str) or not state or len(state) > 200:
        raise GoogleAuthError('expired', 'no pending flow or missing state')
    if int(time.time()) - int(flow.get('created', 0)) > FLOW_TTL_SECONDS:
        raise GoogleAuthError('expired', 'flow expired')
    if not secrets.compare_digest(str(flow.get('state', '')), state):
        raise GoogleAuthError('error', 'state mismatch')
    return flow


def exchange_code(code, verifier):
    """Exchange the authorization code for tokens and return only the ID token."""
    if not isinstance(code, str) or not code or len(code) > 2048:
        raise GoogleAuthError('error', 'missing code')
    try:
        response = requests.post(TOKEN_URL, data={
            'code': code,
            'client_id': settings.GOOGLE_CLIENT_ID,
            'client_secret': settings.GOOGLE_CLIENT_SECRET,
            'redirect_uri': settings.GOOGLE_REDIRECT_URI,
            'grant_type': 'authorization_code',
            'code_verifier': verifier,
        }, headers={'Accept': 'application/json'}, timeout=settings.GOOGLE_TIMEOUT_SECONDS)
    except requests.RequestException as error:
        raise GoogleAuthError('error', f'token endpoint unreachable ({type(error).__name__})')
    if response.status_code != 200:
        raise GoogleAuthError('error', f'token endpoint returned {response.status_code}')
    try:
        token = response.json().get('id_token')
    except ValueError:
        token = None
    if not isinstance(token, str) or not token:
        raise GoogleAuthError('error', 'no id_token in token response')
    return token  # access_token / refresh_token are intentionally discarded


def _transport():
    from google.auth.transport.requests import Request

    class TimeoutRequest(Request):
        def __call__(self, url, method='GET', body=None, headers=None, timeout=None, **kwargs):
            return super().__call__(url, method=method, body=body, headers=headers,
                                    timeout=settings.GOOGLE_TIMEOUT_SECONDS, **kwargs)

    return TimeoutRequest()


def verify_id_token(token, nonce):
    """Verify signature, iss, aud, exp (google-auth) plus nonce and azp; return claims."""
    from google.auth import exceptions as google_exceptions
    from google.oauth2 import id_token

    try:
        claims = id_token.verify_oauth2_token(token, _transport(), audience=settings.GOOGLE_CLIENT_ID,
                                              clock_skew_in_seconds=CLOCK_SKEW_SECONDS)
    except (ValueError, google_exceptions.GoogleAuthError) as error:
        raise GoogleAuthError('error', f'id_token rejected ({type(error).__name__})')
    if claims.get('iss') not in ISSUERS:
        raise GoogleAuthError('error', 'wrong issuer')
    if claims.get('aud') != settings.GOOGLE_CLIENT_ID:
        raise GoogleAuthError('error', 'wrong audience')
    if 'azp' in claims and claims['azp'] != settings.GOOGLE_CLIENT_ID:
        raise GoogleAuthError('error', 'wrong authorized party')
    if not isinstance(claims.get('nonce'), str) or not secrets.compare_digest(claims['nonce'], str(nonce)):
        raise GoogleAuthError('error', 'nonce mismatch')
    sub = claims.get('sub')
    if not isinstance(sub, str) or not sub or len(sub) > 255:
        raise GoogleAuthError('error', 'missing subject')
    return claims


def _email_verified(claims):
    value = claims.get('email_verified')
    return value is True or value == 'true'


def google_is_authoritative(email, claims):
    """Google owns the mailbox: a consumer Gmail address or a Workspace (hosted domain) one."""
    domain = email.rsplit('@', 1)[-1]
    hosted = claims.get('hd')
    return domain in ('gmail.com', 'googlemail.com') or (isinstance(hosted, str) and hosted.lower() == domain)


def _is_admin(user):
    return user.is_staff or user.is_superuser or user.role.name == 'admin'


def _display_name(claims, email):
    name = claims.get('name') or ' '.join(filter(None, [claims.get('given_name'), claims.get('family_name')]))
    name = (name if isinstance(name, str) else '').strip() or email.split('@', 1)[0]
    return name[:150]


def _create_user(claims, email, role_name):
    role = Role.objects.get(name=role_name)
    city = City.objects.order_by('id').first()
    if not city: raise GoogleAuthError('error', 'cities dictionary is empty')
    name = _display_name(claims, email)
    user = User.objects.create_user(email=email, password=None, full_name=name, role=role, city=city, email_verified=True)
    if role.name == 'center':
        Center.objects.create(owner=user, city=city, name=name, address='Укажите адрес центра', phone='',
                              description='Заполните профиль центра.', mark=name[0])
    services.audit(user, 'registered', role=role.name, method='google')
    billing.queue_customer(user)
    return user


def _resolve(claims, flow):
    sub = claims['sub']
    link = SocialAccount.objects.select_for_update().select_related('user__role').filter(provider='google', subject=sub).first()
    if link:
        if link.user.is_blocked: raise GoogleAuthError('blocked', 'linked user is blocked')
        link.last_login_at = timezone.now()
        link.save(update_fields=['last_login_at'])
        return link.user, False
    email = claims.get('email')
    email = email.strip().lower() if isinstance(email, str) else ''
    if not email or not _email_verified(claims):
        raise GoogleAuthError('unverified', 'email not verified by Google')
    existing = User.objects.select_related('role').filter(email__iexact=email).first()
    if existing:
        if existing.is_blocked: raise GoogleAuthError('blocked', 'user is blocked')
        if SocialAccount.objects.filter(user=existing, provider='google').exists():
            raise GoogleAuthError('conflict', 'account already linked to another Google identity')
        if _is_admin(existing) or not existing.email_verified or not google_is_authoritative(email, claims):
            raise GoogleAuthError('use-password', 'automatic linking not allowed')
        SocialAccount.objects.create(user=existing, provider='google', subject=sub, email_at_link=email, last_login_at=timezone.now())
        services.audit(existing, 'google_linked')
        return existing, False
    role_name = flow.get('role') if flow.get('intent') == 'register' and flow.get('role') in SIGNUP_ROLES else 'student'
    user = _create_user(claims, email, role_name)
    SocialAccount.objects.create(user=user, provider='google', subject=sub, email_at_link=email, last_login_at=timezone.now())
    return user, True


def resolve_user(claims, flow):
    """Return (user, created). Lookup is by Google `sub`; never creates duplicates."""
    try:
        with transaction.atomic():
            return _resolve(claims, flow)
    except IntegrityError:
        # A concurrent callback for the same Google account won the race: use its result.
        link = SocialAccount.objects.select_related('user__role').filter(provider='google', subject=claims['sub']).first()
        if link and not link.user.is_blocked:
            return link.user, False
        raise GoogleAuthError('error', 'concurrent sign-up conflict')
