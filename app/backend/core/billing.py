"""Stripe integration of ORT: one Customer per user, hosted card setup, Checkout, webhooks.

Security rules applied throughout:
* the secret key never leaves the server; the browser only receives Stripe-hosted URLs;
* the Stripe Customer is always resolved from the database for the authenticated user,
  never taken from the client;
* every Stripe write uses an idempotency key derived from local row ids;
* card data shown to users comes from Stripe via verified webhooks or server-side API
  reads; PAN/CVC never pass through ORT;
* nothing is logged except internal/Stripe object ids and error codes.
"""
import logging
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

import stripe
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied

from .errors import Conflict
from .models import Application, CardSetup, Payment, PaymentCard, StripeCustomer, StripeWebhookEvent, TrialRegistration

logger = logging.getLogger('core.billing')

ZERO_DECIMAL_CURRENCIES = {'bif', 'clp', 'djf', 'gnf', 'jpy', 'kmf', 'krw', 'mga', 'pyg', 'rwf', 'ugx', 'vnd', 'vuv', 'xaf', 'xof', 'xpf'}


class PaymentsUnavailable(APIException):
    status_code = 503
    default_detail = 'Онлайн-оплата сейчас недоступна. Попробуйте позже.'
    default_code = 'payments_unavailable'


class StripeTemporaryError(APIException):
    status_code = 502
    default_detail = 'Платёжный сервис временно недоступен. Повторите попытку позже.'
    default_code = 'stripe_unavailable'


# --- configuration -----------------------------------------------------------------

def key_environment(key):
    for prefix, environment in (('sk_test_', 'test'), ('rk_test_', 'test'), ('sk_live_', 'live'), ('rk_live_', 'live')):
        if key.startswith(prefix):
            return environment
    return None


def current_environment():
    """Return 'test' or 'live' when Stripe may be used, otherwise raise PaymentsUnavailable.

    The environment comes from the key itself, so a test Customer id can never be sent
    with a live key (and vice versa): all lookups are filtered by this value.
    """
    key = settings.STRIPE_SECRET_KEY
    environment = key_environment(key) if key else None
    if environment is None:
        raise PaymentsUnavailable()
    if environment != settings.STRIPE_MODE:
        logger.error('Stripe disabled: key mode does not match STRIPE_MODE=%s', settings.STRIPE_MODE)
        raise PaymentsUnavailable()
    if environment == 'live' and not settings.STRIPE_ALLOW_LIVE:
        logger.error('Stripe disabled: live key configured without STRIPE_ALLOW_LIVE=1')
        raise PaymentsUnavailable()
    return environment


def payments_enabled():
    try:
        current_environment()
        return True
    except PaymentsUnavailable:
        return False


_client_cache = {}


def get_client():
    """StripeClient v1 services bound to the configured secret key."""
    key = settings.STRIPE_SECRET_KEY
    if key not in _client_cache:
        _client_cache.clear()
        _client_cache[key] = stripe.StripeClient(
            key, max_network_retries=2,
            http_client=stripe.RequestsClient(timeout=settings.STRIPE_TIMEOUT_SECONDS))
    return _client_cache[key].v1


# --- helpers -----------------------------------------------------------------------

def _v(obj, name):
    """Read a field from a Stripe object or a webhook JSON dict."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _id(value):
    """Expandable Stripe field: either an id string or an object with an id."""
    return value if isinstance(value, str) or value is None else _v(value, 'id')


def _describe(error):
    """Short, log-safe description of a Stripe error (class and code only)."""
    code = getattr(error, 'code', None) or ''
    return (type(error).__name__ + (': ' + code if code else ''))[:255]


def _is_definitive(error):
    """Stripe answered with a rejection, so nothing was created and a new key is safe."""
    status = getattr(error, 'http_status', None)
    return status is not None and 400 <= status < 500 and status not in (409, 429)


def minor_units(amount, currency):
    amount = Decimal(amount)
    if currency.lower() in ZERO_DECIMAL_CURRENCIES:
        return int(amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    return int((amount * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def _url(fragment):
    return f'{settings.APP_BASE_URL}/#{fragment}'


# --- customers ---------------------------------------------------------------------

def _customer_row(user, environment):
    row = StripeCustomer.objects.filter(user=user, environment=environment).first()
    if row:
        return row
    try:
        with transaction.atomic():
            return StripeCustomer.objects.create(user=user, environment=environment)
    except IntegrityError:
        return StripeCustomer.objects.get(user=user, environment=environment)


def queue_customer(user):
    """Durable 'outbox' entry created together with the user (inside its transaction)."""
    try:
        environment = current_environment()
    except PaymentsUnavailable:
        return None
    return _customer_row(user, environment)


def ensure_customer(user):
    """Return the active StripeCustomer of `user` for the current environment.

    Safe to call any number of times, concurrently or after failures: the row lock
    serialises callers and the idempotency key only changes after Stripe has
    definitively rejected a request, so a lost response never produces a duplicate.
    """
    environment = current_environment()
    if not user.email_verified:
        raise PermissionDenied('Подтвердите электронную почту, чтобы пользоваться оплатой.')
    row = _customer_row(user, environment)
    if row.status == 'active':
        return row
    failure = None
    with transaction.atomic():
        row = StripeCustomer.objects.select_for_update().get(pk=row.pk)
        if row.status == 'active':
            return row
        params = {'email': user.email, 'metadata': {'ort_user_id': str(user.pk), 'ort_environment': environment}}
        if user.full_name:
            params['name'] = user.full_name
        try:
            customer = get_client().customers.create(
                params=params, options={'idempotency_key': f'ort-customer-{environment}-u{user.pk}-a{row.attempt}'})
            if bool(_v(customer, 'livemode')) != (environment == 'live') or not str(_v(customer, 'id') or '').startswith('cus_'):
                raise stripe.InvalidRequestError('Unexpected customer returned', None, code='environment_mismatch')
        except stripe.StripeError as error:
            failure = error
            row.status = 'failed'
            row.last_error = _describe(error)
            if _is_definitive(error):
                row.attempt += 1
            row.save(update_fields=['status', 'last_error', 'attempt', 'updated_at'])
        else:
            row.stripe_customer_id = customer.id
            row.status = 'active'
            row.last_error = ''
            row.save(update_fields=['stripe_customer_id', 'status', 'last_error', 'updated_at'])
    if failure is not None:
        logger.warning('Stripe customer creation failed for user %s (%s)', user.pk, row.last_error)
        raise StripeTemporaryError()
    logger.info('Stripe customer %s linked to user %s (%s)', row.stripe_customer_id, user.pk, environment)
    return row


def create_customer_after_registration(user):
    """Best effort right after sign-up. Never raises: Stripe must not break registration."""
    try:
        return ensure_customer(user)
    except (PaymentsUnavailable, StripeTemporaryError, PermissionDenied):
        return None
    except Exception:  # pragma: no cover - defensive, registration must succeed
        logger.exception('Unexpected error while creating Stripe customer for user %s', user.pk)
        return None


def _confirm_remote_customer(row, user):
    """Check in Stripe that the stored Customer still exists and belongs to `user`.

    Returns False when it was deleted in the Dashboard (the row is reset for re-creation).
    """
    try:
        remote = get_client().customers.retrieve(row.stripe_customer_id)
    except stripe.StripeError as error:
        if getattr(error, 'http_status', None) != 404:
            raise StripeTemporaryError()
        remote = {'deleted': True}
    if _v(remote, 'deleted'):
        StripeCustomer.objects.filter(pk=row.pk).update(
            stripe_customer_id=None, status='pending', attempt=row.attempt + 1, last_error='customer_deleted_in_stripe')
        logger.warning('Stripe customer of user %s was deleted remotely; it will be re-created', user.pk)
        return False
    owner = _v(_v(remote, 'metadata'), 'ort_user_id')
    if owner != str(user.pk) or bool(_v(remote, 'livemode')) != (row.environment == 'live'):
        logger.error('Stripe customer %s does not belong to user %s', row.stripe_customer_id, user.pk)
        raise PermissionDenied('Платёжный профиль не прошёл проверку. Обратитесь в поддержку.')
    return True


def customer_for_user(user):
    """Active customer of the user after a remote ownership check."""
    row = ensure_customer(user)
    if not _confirm_remote_customer(row, user):
        row = ensure_customer(user)
    if row.user_id != user.pk:  # defensive: never use another user's customer
        raise PermissionDenied('Недостаточно прав для этого действия.')
    return row


# --- cards -------------------------------------------------------------------------

def card_payload(card):
    return {'id': card.id, 'brand': card.brand, 'last4': card.last4, 'expMonth': card.exp_month, 'expYear': card.exp_year}


def cards_overview(user):
    """Saved cards of the current user only. Creates the Customer lazily for old accounts."""
    if not payments_enabled():
        return {'enabled': False, 'cards': [], 'setup': None, 'customer': None}
    environment = current_environment()
    try:
        row = ensure_customer(user)
    except StripeTemporaryError:
        row = StripeCustomer.objects.filter(user=user, environment=environment).first()
    cards = PaymentCard.objects.filter(customer__user=user, customer__environment=environment, status='active').order_by('-created_at', '-id')
    setup = CardSetup.objects.filter(customer__user=user, customer__environment=environment).order_by('-created_at', '-id').first()
    return {'enabled': True, 'environment': environment,
            'customer': row.status if row else 'pending',
            'cards': [card_payload(card) for card in cards],
            'setup': {'id': setup.id, 'status': setup.status, 'error': setup.error_message, 'created': setup.created_at.isoformat()} if setup else None}


def start_card_setup(user):
    """Create a Stripe-hosted Checkout Session in setup mode for the user's own Customer."""
    row = customer_for_user(user)
    environment = row.environment
    setup = CardSetup.objects.create(customer=row)
    metadata = {'ort_user_id': str(user.pk), 'ort_card_setup_id': str(setup.pk), 'ort_environment': environment}
    try:
        session = get_client().checkout.sessions.create(params={
            'mode': 'setup',
            'customer': row.stripe_customer_id,
            'payment_method_types': ['card'],
            'client_reference_id': f'card-setup-{setup.pk}',
            'metadata': metadata,
            'setup_intent_data': {'metadata': metadata},
            'success_url': _url('/dashboard/student/cards?setup=done'),
            'cancel_url': _url('/dashboard/student/cards?setup=cancelled'),
        }, options={'idempotency_key': f'ort-card-setup-{environment}-{setup.pk}'})
    except stripe.StripeError as error:
        setup.status = 'failed'
        setup.error_message = _describe(error)
        setup.save(update_fields=['status', 'error_message', 'updated_at'])
        logger.warning('Card setup session failed for user %s (%s)', user.pk, setup.error_message)
        raise StripeTemporaryError()
    setup.checkout_session_id = session.id
    setup.save(update_fields=['checkout_session_id', 'updated_at'])
    return session.url


def delete_card(user, card_id):
    """Detach a saved card. Only cards of the user's own Customer are reachable."""
    environment = current_environment()
    card = get_object_or_404(PaymentCard.objects.select_related('customer'), pk=card_id,
                             customer__user=user, customer__environment=environment, status='active')
    client = get_client()
    try:
        method = client.payment_methods.retrieve(card.stripe_payment_method_id)
    except stripe.StripeError as error:
        if getattr(error, 'http_status', None) == 404:
            method = None
        else:
            raise StripeTemporaryError()
    owner = _id(_v(method, 'customer'))
    if owner and owner != card.customer.stripe_customer_id:
        logger.error('Payment method %s is attached to another customer; refusing to detach', card.stripe_payment_method_id)
        raise PermissionDenied('Недостаточно прав для этого действия.')
    if owner:
        try:
            client.payment_methods.detach(card.stripe_payment_method_id,
                                          options={'idempotency_key': f'ort-detach-{environment}-{card.pk}'})
        except stripe.StripeError:
            raise StripeTemporaryError()
    card.status = 'detached'
    card.save(update_fields=['status', 'updated_at'])
    return card


def _upsert_card(customer, method):
    """Store display data of a card PaymentMethod that Stripe reports attached to `customer`."""
    if _id(_v(method, 'customer')) != customer.stripe_customer_id or _v(method, 'type') != 'card':
        return None
    method_id = _v(method, 'id')
    existing = PaymentCard.objects.select_for_update().filter(stripe_payment_method_id=method_id).first()
    if existing and existing.customer_id != customer.pk:
        logger.error('Payment method %s already linked to another customer; ignored', method_id)
        return None
    card = _v(method, 'card')
    values = {'brand': str(_v(card, 'brand') or '')[:30], 'last4': str(_v(card, 'last4') or '')[:4],
              'exp_month': _v(card, 'exp_month'), 'exp_year': _v(card, 'exp_year'), 'status': 'active'}
    if existing:
        for key, value in values.items():
            setattr(existing, key, value)
        existing.save()
        return existing
    return PaymentCard.objects.create(customer=customer, stripe_payment_method_id=method_id, **values)


# --- payments ----------------------------------------------------------------------

COURSE_CHECKOUT_CLOSED = ('checkout_expired', 'checkout_async_failed')


def course_checkout_active(payment):
    if payment.method != 'online' or payment.status == 'succeeded' or payment.failure_message in COURSE_CHECKOUT_CLOSED:
        return False
    if payment.checkout_session_id:
        return True  # A declined card does not close the hosted Checkout.
    # The URL is only returned after its session id has been committed.
    return payment.status == 'pending' and payment.checkout_request.get('expires_at', 0) > timezone.now().timestamp()


def _course_amount_due(application):
    if application.status != 'accepted':
        raise Conflict('Оплата доступна после принятия заявки учебным центром.')
    summary = payment_summary(application)
    if summary['balance_due'] <= 0:
        raise Conflict('Для этой заявки оплата не требуется.')
    if summary['booking_due'] > 0:
        return 'booking', summary['booking_due']
    if not summary['can_pay_balance']:
        raise Conflict('Остаток курса можно оплатить после начала занятий.')
    return 'balance', summary['balance_due']


def _course_checkout_payload(payment, application, row):
    metadata = {'ort_payment_id': str(payment.pk), 'ort_user_id': str(payment.user_id),
                'ort_application_id': str(application.pk), 'ort_environment': payment.environment}
    purpose = 'бронь' if payment.purpose == 'booking' else 'остаток курса'
    return {
        'mode': 'payment',
        'customer': row.stripe_customer_id,
        'client_reference_id': f'payment-{payment.pk}',
        'line_items': [{'quantity': 1, 'price_data': {
            'currency': payment.currency.lower(), 'unit_amount': minor_units(payment.amount, payment.currency),
            'product_data': {'name': f'{application.cohort.course.title} — {purpose}'[:250]},
        }}],
        'metadata': metadata,
        'payment_intent_data': {'metadata': metadata},
        'expires_at': int(timezone.now().timestamp()) + 3600,
        'success_url': _url('/dashboard/student/applications?payment=done'),
        'cancel_url': _url('/dashboard/student/applications?payment=cancelled'),
    }


def _mark_checkout_closed(payment, reason):
    payment.status = 'failed'
    payment.failure_message = reason
    payment.save(update_fields=['status', 'failure_message', 'updated_at'])


def _course_session_state(payment, session, environment):
    if not _payment_matches(payment, session, _id(_v(session, 'customer')),
            _v(session, 'amount_total'), _v(session, 'currency'), environment):
        raise StripeTemporaryError()
    if _v(session, 'payment_status') == 'paid':
        _mark_paid(payment, _id(_v(session, 'payment_intent')))
        return 'paid', None
    if _v(session, 'status') == 'expired':
        _mark_checkout_closed(payment, 'checkout_expired')
        return 'expired', None
    if _v(session, 'status') == 'open' and _v(session, 'url'):
        return 'open', _v(session, 'url')
    return 'processing', None


def _reconcile_course_checkout(payment, client, environment):
    try:
        session = client.checkout.sessions.retrieve(payment.checkout_session_id)
    except stripe.StripeError as error:
        raise StripeTemporaryError() from error
    return _course_session_state(payment, session, environment)


def _locked_course_application(user, application_id):
    return get_object_or_404(
        Application.objects.select_for_update(of=('self',)).select_related('cohort__course'),
        pk=application_id, student=user,
    )


@transaction.atomic
def _reserve_course_checkout(user, application_id, row, client, expected_purpose):
    application = _locked_course_application(user, application_id)
    purpose, amount = _course_amount_due(application)
    if expected_purpose and expected_purpose != purpose:
        raise Conflict('Назначение оплаты изменилось. Проверьте обновлённый статус заявки.')
    active = [p for p in application.payments.select_related('stripe_customer') if course_checkout_active(p)]
    if len(active) > 1:
        raise Conflict('Проверяем ранее начатые платежи. Откройте «Мои заявки» и дождитесь обновления статуса.')
    payment = active[0] if active else None
    if payment:
        if payment.user_id != user.pk or payment.stripe_customer_id != row.pk or payment.environment != row.environment:
            raise Conflict('Сначала дождитесь завершения предыдущей оплаты курса.')
        state, url = ('reserved', None)
        if payment.checkout_session_id:
            state, url = _reconcile_course_checkout(payment, client, row.environment)
        if state == 'paid':
            return None, None  # Commit the confirmation before asking the client to reload.
        if state == 'processing':
            raise Conflict('Stripe ещё обрабатывает платёж. Проверьте статус в разделе «Мои заявки».')
        if state != 'expired':
            if payment.purpose != purpose or payment.amount != amount or payment.currency.lower() != settings.STRIPE_CURRENCY:
                raise Conflict('Сумма изменилась. Дождитесь завершения предыдущей оплаты курса.')
            return payment.pk, url

    payment = Payment.objects.create(
        application=application, purpose=purpose, method='online', user=user,
        stripe_customer=row, environment=row.environment, amount=amount, currency=settings.STRIPE_CURRENCY.upper(),
        idempotency_key=f'ort-course-checkout-{uuid4().hex}',
    )
    payment.checkout_request = _course_checkout_payload(payment, application, row)
    payment.save(update_fields=['checkout_request'])
    return payment.pk, None


def start_checkout(user, application_id, expected_purpose=None):
    """Commit the payment and its exact Stripe request before contacting Checkout."""
    current_environment()
    initial = get_object_or_404(Application.objects.select_related('cohort'), pk=application_id, student=user)
    _course_amount_due(initial)
    row = customer_for_user(user)
    client = get_client()
    payment_id, url = _reserve_course_checkout(user, application_id, row, client, expected_purpose)
    if payment_id is None:
        raise Conflict('Оплата подтверждена. Проверьте обновлённый статус заявки.')
    if url:
        return url

    failure = None
    with transaction.atomic():
        application = _locked_course_application(user, application_id)
        payment = application.payments.select_related('stripe_customer').get(pk=payment_id)
        if not course_checkout_active(payment):
            raise Conflict('Статус оплаты изменился. Обновите заявку.')
        if payment.checkout_session_id:
            state, url = _reconcile_course_checkout(payment, client, row.environment)
        else:
            if _course_amount_due(application) != (payment.purpose, payment.amount):
                raise Conflict('Сумма изменилась. Обновите заявку.')
            try:
                session = client.checkout.sessions.create(
                    params=payment.checkout_request, options={'idempotency_key': payment.idempotency_key},
                )
            except stripe.StripeError as error:
                payment.failure_message = _describe(error)
                if _is_definitive(error) and not isinstance(error, stripe.IdempotencyError):
                    payment.status = 'failed'
                payment.save(update_fields=['failure_message', 'status', 'updated_at'])
                failure = error
                state = None
            else:
                payment.checkout_session_id = session.id
                payment.failure_message = ''
                payment.save(update_fields=['checkout_session_id', 'failure_message', 'updated_at'])
                state, url = _course_session_state(payment, session, row.environment)
    if failure is not None:
        logger.warning('Checkout session failed for payment %s (%s)', payment.pk, payment.failure_message)
        raise StripeTemporaryError() from failure
    if state != 'open' or not url:
        raise Conflict('Статус оплаты изменился. Проверьте заявку.')
    return url


def start_trial_checkout(user, registration_id):
    """Create or reuse Stripe Checkout for a paid trial test booking."""
    environment = current_environment()
    currency = settings.STRIPE_CURRENCY
    row = customer_for_user(user)
    client = get_client()
    with transaction.atomic():
        registration = get_object_or_404(
            TrialRegistration.objects.select_for_update(of=('self',)).select_related('trial_test'),
            pk=registration_id, student=user)
        if registration.status == 'registered':
            return None
        if registration.status != 'pending_payment':
            raise Conflict('Для этой записи оплата больше не требуется.')
        trial = registration.trial_test
        if trial.price <= 0:
            raise Conflict('Для бесплатного теста оплата не требуется.')
        payment = Payment.objects.select_for_update().filter(
            trial_registration=registration, method='online', purpose='trial', status__in=['pending', 'failed'],
            amount=trial.price, currency=currency.upper(), environment=environment,
            stripe_customer=row).order_by('-id').first()
        if payment and payment.checkout_session_id:
            try:
                session = client.checkout.sessions.retrieve(payment.checkout_session_id)
            except stripe.StripeError as error:
                raise StripeTemporaryError() from error
            if not _payment_matches(payment, session, _id(_v(session, 'customer')),
                    _v(session, 'amount_total'), _v(session, 'currency'), environment):
                raise StripeTemporaryError()
            if _v(session, 'payment_status') == 'paid':
                _mark_paid(payment, _id(_v(session, 'payment_intent')))
                return None
            if _v(session, 'status') == 'open':
                return _v(session, 'url')
            if _v(session, 'status') != 'expired':
                raise Conflict('Stripe ещё обрабатывает платёж. Проверьте статус в разделе «Мои тесты».')
        if payment is None:
            payment = Payment.objects.create(application=None, trial_registration=registration,
                purpose='trial', method='online', user=user, stripe_customer=row, environment=environment,
                amount=trial.price, currency=currency.upper(),
                idempotency_key=f'ort-trial-{environment}-{registration.pk}-{uuid4().hex}')
        metadata = {'ort_payment_id': str(payment.pk), 'ort_user_id': str(user.pk),
            'ort_trial_registration_id': str(registration.pk), 'ort_environment': environment}
        try:
            session = client.checkout.sessions.create(params={
                'mode': 'payment', 'customer': row.stripe_customer_id,
                'client_reference_id': f'trial-payment-{payment.pk}',
                'line_items': [{'quantity': 1, 'price_data': {
                    'currency': currency, 'unit_amount': minor_units(trial.price, currency),
                    'product_data': {'name': f'Пробный тест — {trial.title}'[:250]}}}],
                'metadata': metadata, 'payment_intent_data': {'metadata': metadata},
                # Stripe requires at least 30 minutes from the moment it receives the
                # request. Leave margin for network latency and clock skew.
                'expires_at': int(timezone.now().timestamp()) + 60 * 60,
                'success_url': _url(f'/dashboard/student/tests?trialPayment={registration.pk}'),
                'cancel_url': _url('/trials?payment=cancelled'),
            }, options={'idempotency_key': f'ort-trial-checkout-{environment}-p{payment.pk}-a{payment.attempt}'})
        except stripe.StripeError as error:
            if _is_definitive(error):
                payment.attempt += 1
            payment.failure_message = _describe(error)
            payment.save()
            failure = error
        else:
            payment.checkout_session_id = session.id
            payment.attempt += 1
            payment.status = 'pending'
            payment.failure_message = ''
            payment.save()
            failure = None
    if failure is not None:
        logger.warning('Trial checkout failed for payment %s (%s)', payment.pk, payment.failure_message)
        raise StripeTemporaryError()
    return session.url


def refresh_trial_payment_status(user, registration_id):
    """Reconcile a returning student's trial registration against Stripe Checkout."""
    registration = get_object_or_404(TrialRegistration.objects.select_related('trial_test'),
        pk=registration_id, student=user)
    if registration.status != 'pending_payment':
        return registration.status
    environment = current_environment()
    payment = registration.payments.filter(method='online', purpose='trial',
        environment=environment, user=user, checkout_session_id__isnull=False).exclude(checkout_session_id='').order_by('-id').first()
    if payment is None:
        return registration.status
    try:
        session = get_client().checkout.sessions.retrieve(payment.checkout_session_id)
    except stripe.StripeError:
        logger.warning('Could not refresh Stripe status for trial payment %s', payment.pk)
        return registration.status
    customer = payment.stripe_customer
    if (customer is None or customer.user_id != user.pk or customer.environment != environment
            or not customer.stripe_customer_id
            or _id(_v(session, 'customer')) != customer.stripe_customer_id):
        return registration.status
    if _v(session, 'status') == 'expired':
        with transaction.atomic():
            locked_registration = TrialRegistration.objects.select_for_update().get(pk=registration.pk, student=user)
            locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)
            if locked_payment.checkout_session_id != payment.checkout_session_id:
                return locked_registration.status
            if locked_payment.status == 'pending':
                locked_payment.status = 'failed'
                locked_payment.failure_message = 'checkout_expired'
                locked_payment.save(update_fields=['status', 'failure_message', 'updated_at'])
            if locked_registration.status == 'pending_payment' and not locked_registration.payments.filter(status='pending').exists():
                locked_registration.status = 'cancelled'
                locked_registration.save(update_fields=['status'])
            return locked_registration.status
    if (_v(session, 'payment_status') != 'paid'
            or not _payment_matches(payment, session, customer.stripe_customer_id,
                _v(session, 'amount_total'), _v(session, 'currency'), environment)):
        return registration.status
    with transaction.atomic():
        locked_registration = TrialRegistration.objects.select_for_update().get(pk=registration.pk, student=user)
        locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if (locked_registration.status == 'pending_payment' and locked_payment.status != 'succeeded'
                and locked_payment.checkout_session_id == payment.checkout_session_id):
            _mark_paid(locked_payment, _id(_v(session, 'payment_intent')))
        locked_registration.refresh_from_db(fields=['status'])
        return locked_registration.status


@transaction.atomic
def refresh_application_payment_status(user, application_id):
    """Reconcile each active hosted Checkout, including older parallel attempts."""
    application = _locked_course_application(user, application_id)
    if payments_enabled():
        environment = current_environment()
        for payment in application.payments.filter(environment=environment).select_related('stripe_customer'):
            if not course_checkout_active(payment) or not payment.checkout_session_id or payment.user_id != user.pk:
                continue
            try:
                _reconcile_course_checkout(payment, get_client(), environment)
            except StripeTemporaryError:
                logger.warning('Could not refresh Stripe status for course payment %s', payment.pk)
    return payment_summary(application)


def payment_status(application):
    return payment_summary(application)['status']


def payment_summary(application):
    payments = list(application.payments.all())
    paid = sum((item.amount for item in payments if item.status == 'succeeded'), Decimal('0.00'))
    # A course payment covers the booking first, then the remaining balance.
    booking_paid = min(application.booking_fee_snapshot, paid)
    booking_due = max(Decimal('0.00'), application.booking_fee_snapshot - booking_paid)
    balance_due = max(Decimal('0.00'), application.price_snapshot - paid)
    active = [item for item in payments if course_checkout_active(item)]
    started = timezone.localdate() >= application.cohort.start_date
    if application.status != 'accepted' or application.price_snapshot <= 0:
        status = 'not-required'
    elif balance_due <= 0:
        status = 'paid'
    elif any(item.checkout_session_id for item in active):
        status = 'payment-pending'
    elif booking_due > 0:
        status = 'booking-unpaid'
    elif started or application.booking_fee_snapshot == 0:
        status = 'balance-due'
    else:
        status = 'booking-paid'
    return {'status': status, 'paid': paid, 'booking_due': booking_due, 'balance_due': balance_due,
        'online_checkout_active': bool(active),
        'booking_amount': application.booking_fee_snapshot, 'booking_paid': booking_due == 0,
        'can_pay_balance': (started or application.booking_fee_snapshot == 0) and booking_due == 0,
        'history': [{'amount': str(item.amount), 'purpose': item.purpose, 'method': item.method,
            'status': item.status, 'paid_at': item.paid_at.isoformat() if item.paid_at else None}
            for item in payments]}


# --- webhooks ----------------------------------------------------------------------

def _known_customer(customer_id, environment):
    if not customer_id:
        return None
    return StripeCustomer.objects.filter(environment=environment, stripe_customer_id=customer_id, status='active').first()


def _metadata_matches(obj, customer):
    owner = _v(_v(obj, 'metadata') or {}, 'ort_user_id')
    if owner and owner != str(customer.user_id):
        logger.error('Stripe object %s: metadata user does not match customer owner', _v(obj, 'id'))
        return False
    return True


def _setup_for(obj, customer):
    setup_id = _v(_v(obj, 'metadata') or {}, 'ort_card_setup_id')
    setup = None
    if setup_id and str(setup_id).isdigit():
        setup = CardSetup.objects.select_for_update().filter(pk=int(setup_id), customer=customer).first()
    return setup or CardSetup.objects.select_for_update().filter(setup_intent_id=_v(obj, 'id'), customer=customer).first()


def on_setup_intent_succeeded(intent, environment):
    customer = _known_customer(_id(_v(intent, 'customer')), environment)
    if customer is None or not _metadata_matches(intent, customer):
        return
    method_id = _id(_v(intent, 'payment_method'))
    if method_id:
        try:
            method = get_client().payment_methods.retrieve(method_id)
        except stripe.StripeError:
            raise StripeTemporaryError()  # webhook answers 500, Stripe retries later
        _upsert_card(customer, method)
    setup = _setup_for(intent, customer)
    if setup:
        setup.status = 'succeeded'
        setup.setup_intent_id = _v(intent, 'id')
        setup.error_message = ''
        setup.save(update_fields=['status', 'setup_intent_id', 'error_message', 'updated_at'])


def on_setup_intent_failed(intent, environment):
    customer = _known_customer(_id(_v(intent, 'customer')), environment)
    if customer is None or not _metadata_matches(intent, customer):
        return
    setup = _setup_for(intent, customer)
    if setup and setup.status != 'succeeded':
        error = _v(intent, 'last_setup_error')
        setup.status = 'failed'
        setup.setup_intent_id = _v(intent, 'id')
        setup.error_message = str(_v(error, 'code') or _v(error, 'decline_code') or 'setup_failed')[:255]
        setup.save(update_fields=['status', 'setup_intent_id', 'error_message', 'updated_at'])


def on_payment_method_attached(method, environment):
    customer = _known_customer(_id(_v(method, 'customer')), environment)
    if customer is not None:
        _upsert_card(customer, method)


def on_payment_method_detached(method, environment):
    PaymentCard.objects.filter(stripe_payment_method_id=_v(method, 'id'), customer__environment=environment).update(status='detached')


def _mark_paid(payment, transaction_id):
    if payment.status == 'succeeded':
        return
    payment.status = 'succeeded'
    payment.failure_message = ''
    payment.paid_at = timezone.now()
    if transaction_id:
        payment.provider_transaction_id = transaction_id
    payment.save(update_fields=['status', 'failure_message', 'provider_transaction_id', 'paid_at', 'updated_at'])
    from .services import notify
    if payment.trial_registration_id:
        registration = payment.trial_registration
        if registration.status in ['attended', 'missed']:
            return
        registration.status = 'registered'
        registration.save(update_fields=['status'])
        trial = registration.trial_test
        notify(payment.user, 'Оплата получена — вы записаны на тест',
            f'{trial.title}: оплата {payment.amount} сом подтверждена. Дата: {timezone.localtime(trial.starts_at).strftime("%d.%m.%Y %H:%M")}.',
            link='/dashboard/student/tests')
    elif payment.application_id:
        notify(payment.user, 'Оплата получена', f'{payment.application.cohort.course.title}: оплата подтверждена.',
            link='/dashboard/student/applications')


def _payment_matches(payment, obj, customer_id, amount, currency, environment):
    meta_payment = _v(_v(obj, 'metadata') or {}, 'ort_payment_id')
    checks = [payment.environment == environment,
              payment.stripe_customer is not None and payment.stripe_customer.stripe_customer_id == customer_id,
              meta_payment == str(payment.pk),
              amount == minor_units(payment.amount, payment.currency),
              str(currency or '').lower() == payment.currency.lower()]
    if not all(checks):
        logger.error('Stripe object %s does not match payment %s; ignored', _v(obj, 'id'), payment.pk)
        return False
    return True


def on_checkout_completed(session, environment):
    customer = _known_customer(_id(_v(session, 'customer')), environment)
    if customer is None or not _metadata_matches(session, customer):
        return
    if _v(session, 'mode') == 'setup':
        setup = CardSetup.objects.select_for_update().filter(checkout_session_id=_v(session, 'id'), customer=customer).first()
        intent_id = _id(_v(session, 'setup_intent'))
        if setup and intent_id and not setup.setup_intent_id:
            setup.setup_intent_id = intent_id
            setup.save(update_fields=['setup_intent_id', 'updated_at'])
        return
    payment = _payment_for_checkout(session)
    if payment is None or not _payment_matches(payment, session, customer.stripe_customer_id,
                                               _v(session, 'amount_total'), _v(session, 'currency'), environment):
        return
    if _v(session, 'payment_status') == 'paid':
        if not payment.checkout_session_id:
            payment.checkout_session_id = _v(session, 'id')
            payment.save(update_fields=['checkout_session_id', 'updated_at'])
        _mark_paid(payment, _id(_v(session, 'payment_intent')))


def _payment_for_checkout(session):
    session_id = _v(session, 'id')
    if not session_id:
        return None
    payments = Payment.objects.filter(method='online')
    payment = _lock_payment(payments.filter(checkout_session_id=session_id))
    if payment:
        return payment
    payment_id = _v(_v(session, 'metadata') or {}, 'ort_payment_id')
    if payment_id and str(payment_id).isdigit():
        return _lock_payment(payments.filter(
            Q(checkout_session_id__isnull=True) | Q(checkout_session_id=session_id), pk=int(payment_id),
        ))
    return None


def _close_from_checkout_event(session, environment, reason):
    customer_id = _id(_v(session, 'customer'))
    customer = _known_customer(customer_id, environment)
    if customer is None or not _metadata_matches(session, customer):
        return
    payment = _payment_for_checkout(session)
    if payment is None or payment.status == 'succeeded' or payment.user_id != customer.user_id:
        return
    if not _payment_matches(payment, session, customer_id, _v(session, 'amount_total'),
            _v(session, 'currency'), environment):
        return
    _mark_checkout_closed(payment, reason)
    registration = payment.trial_registration
    if registration and registration.status == 'pending_payment' and not registration.payments.filter(status='pending').exists():
        registration.status = 'cancelled'
        registration.save(update_fields=['status'])


def on_checkout_expired(session, environment):
    _close_from_checkout_event(session, environment, 'checkout_expired')


def on_checkout_async_payment_failed(session, environment):
    _close_from_checkout_event(session, environment, 'checkout_async_failed')


def _lock_payment(queryset):
    # Serialize webhooks with Checkout, cash recording and cancellation.
    match = queryset.values('pk', 'application_id', 'trial_registration_id').first()
    if match is None:
        return None
    if match['trial_registration_id']:
        TrialRegistration.objects.select_for_update().get(pk=match['trial_registration_id'])
    elif match['application_id']:
        Application.objects.select_for_update().get(pk=match['application_id'])
    return queryset.select_for_update().filter(pk=match['pk']).first()


def _payment_for_intent(intent):
    payment_id = _v(_v(intent, 'metadata') or {}, 'ort_payment_id')
    if not payment_id or not str(payment_id).isdigit():
        return None
    return _lock_payment(Payment.objects.filter(pk=int(payment_id)))


def on_payment_intent_succeeded(intent, environment):
    payment = _payment_for_intent(intent)
    customer_id = _id(_v(intent, 'customer'))
    if payment is None or _known_customer(customer_id, environment) is None:
        return
    if _payment_matches(payment, intent, customer_id, _v(intent, 'amount_received') or _v(intent, 'amount'), _v(intent, 'currency'), environment):
        _mark_paid(payment, _v(intent, 'id'))


def on_payment_intent_failed(intent, environment):
    payment = _payment_for_intent(intent)
    customer_id = _id(_v(intent, 'customer'))
    if (payment is None or _known_customer(customer_id, environment) is None or payment.status == 'succeeded'
            or payment.failure_message in COURSE_CHECKOUT_CLOSED):
        return
    if _payment_matches(payment, intent, customer_id, _v(intent, 'amount'), _v(intent, 'currency'), environment):
        error = _v(intent, 'last_payment_error')
        payment.status = 'failed'
        payment.failure_message = str(_v(error, 'decline_code') or _v(error, 'code') or 'payment_failed')[:255]
        payment.save(update_fields=['status', 'failure_message', 'updated_at'])


HANDLERS = {
    'setup_intent.succeeded': on_setup_intent_succeeded,
    'setup_intent.setup_failed': on_setup_intent_failed,
    'payment_method.attached': on_payment_method_attached,
    'payment_method.detached': on_payment_method_detached,
    'checkout.session.completed': on_checkout_completed,
    'checkout.session.async_payment_succeeded': on_checkout_completed,
    'checkout.session.async_payment_failed': on_checkout_async_payment_failed,
    'checkout.session.expired': on_checkout_expired,
    'payment_intent.succeeded': on_payment_intent_succeeded,
    'payment_intent.payment_failed': on_payment_intent_failed,
}


def handle_event(event, environment):
    """Process a verified event exactly once. Returns 'processed' or 'duplicate'.

    The event id is stored in the same transaction as the handler's changes, so a
    failure rolls both back and Stripe's retry is processed again.
    """
    with transaction.atomic():
        try:
            with transaction.atomic():
                StripeWebhookEvent.objects.create(event_id=event['id'], event_type=event['type'], environment=environment)
        except IntegrityError:
            return 'duplicate'
        handler = HANDLERS.get(event['type'])
        if handler:
            handler(event['data']['object'], environment)
    return 'processed'
