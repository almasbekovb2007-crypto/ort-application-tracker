"""Stripe integration tests. Stripe is replaced by an in-memory fake: no network, no real keys."""
import hashlib
import hmac
import json
import re
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import stripe
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from core import billing
from core.models import (Application, CardSetup, Category, Center, City, Cohort, Course, Language, Notification,
                         Payment, PaymentCard, Role, StripeCustomer, StripeWebhookEvent, Teacher, TrialTest, User)

PASSWORD = 'Test-Only-Strong-2026!'
WEBHOOK_SECRET = 'whsec_unit_test_only'
TEST_KEYS = dict(STRIPE_SECRET_KEY='sk_test_unit_only', STRIPE_MODE='test', STRIPE_ALLOW_LIVE=False,
                 STRIPE_WEBHOOK_SECRET=WEBHOOK_SECRET, STRIPE_CURRENCY='kgs', APP_BASE_URL='http://localhost:8088')
WEBHOOK_URL = '/api/v1/payments/stripe/webhook/'


class FakeStripe:
    """Minimal model of the StripeClient v1 services used by core.billing."""

    def __init__(self, livemode=False):
        self.livemode = livemode
        self.customers_by_id, self.customers_by_key = {}, {}
        self.sessions, self.sessions_by_key, self.methods = {}, {}, {}
        self.calls = []
        self.customer_errors = []
        self.lost_checkout_responses = 0
        self.checkout_retrieve_errors = []
        self.customers = SimpleNamespace(create=self._customer_create, retrieve=self._customer_retrieve)
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._session_create, retrieve=self._session_retrieve))
        self.payment_methods = SimpleNamespace(retrieve=self._pm_retrieve, detach=self._pm_detach)

    def _customer_create(self, params=None, options=None):
        self.calls.append(('customers.create', params, options))
        if self.customer_errors:
            raise self.customer_errors.pop(0)
        key = options['idempotency_key']
        if key not in self.customers_by_key:  # Stripe replays the same object for the same key
            cid = f'cus_fake{len(self.customers_by_id) + 1}'
            customer = SimpleNamespace(id=cid, livemode=self.livemode, deleted=False, email=params['email'],
                                       metadata=SimpleNamespace(**params['metadata']))
            self.customers_by_id[cid] = self.customers_by_key[key] = customer
        return self.customers_by_key[key]

    def _customer_retrieve(self, cid, params=None, options=None):
        return self.customers_by_id[cid]

    def _session_create(self, params=None, options=None):
        self.calls.append(('checkout.sessions.create', params, options))
        key = options['idempotency_key']
        if key in self.sessions_by_key:
            previous = self.sessions_by_key[key]
            if previous.params != params:
                raise stripe.IdempotencyError('Parameters changed for the same idempotency key')
            return previous
        sid = f'cs_test_fake{len(self.sessions) + 1}'
        session = SimpleNamespace(id=sid, url=f'https://checkout.stripe.com/c/pay/{sid}', status='open',
                                  customer=params['customer'], params=params, metadata=params.get('metadata'),
                                  payment_status='unpaid')
        if params['mode'] == 'payment':
            price = params['line_items'][0]['price_data']
            session.amount_total, session.currency = price['unit_amount'], price['currency']
        self.sessions[sid] = session
        self.sessions_by_key[key] = session
        if self.lost_checkout_responses:
            self.lost_checkout_responses -= 1
            raise stripe.APIConnectionError('Response lost after Checkout creation')
        return session

    def _session_retrieve(self, sid, params=None, options=None):
        if self.checkout_retrieve_errors:
            raise self.checkout_retrieve_errors.pop(0)
        return self.sessions[sid]

    def add_card(self, customer_id, pm_id='pm_fake1', last4='4242'):
        self.methods[pm_id] = SimpleNamespace(id=pm_id, type='card', customer=customer_id,
                                              card=SimpleNamespace(brand='visa', last4=last4, exp_month=12, exp_year=2034))
        return self.methods[pm_id]

    def _pm_retrieve(self, pm_id, params=None, options=None):
        return self.methods[pm_id]

    def _pm_detach(self, pm_id, params=None, options=None):
        self.calls.append(('payment_methods.detach', pm_id, options))
        self.methods[pm_id].customer = None
        return self.methods[pm_id]

    def count(self, name):
        return sum(1 for call in self.calls if call[0] == name)


def signed(payload, secret=WEBHOOK_SECRET, timestamp=None):
    timestamp = timestamp or int(time.time())
    signature = hmac.new(secret.encode(), f'{timestamp}.{payload}'.encode(), hashlib.sha256).hexdigest()
    return f't={timestamp},v1={signature}'


@override_settings(**TEST_KEYS)
class BillingTests(TestCase):
    def test_paid_trial_recovers_on_return_and_cannot_be_charged_again(self):
        trial = TrialTest.objects.create(center=self.cohort.center, title='Тест <ОРТ>',
            starts_at=timezone.now() + timedelta(days=3), capacity=5, address='Бишкек', price=200)
        self.api.force_login(self.student)
        booked = self.api.post(f'/api/v1/trial-tests/{trial.pk}/registrations/',
            {'name': 'Ученик', 'phone': '+996555111222'}, format='json')
        self.assertEqual(booked.status_code, 201, booked.content)
        registration = booked.json()['id']
        payment = Payment.objects.get(trial_registration_id=registration)
        session = self.fake.sessions[payment.checkout_session_id]
        session.status, session.payment_status, session.payment_intent = 'complete', 'paid', 'pi_trial_paid'
        payment.status = 'failed'  # a previous attempt with another card failed
        payment.save(update_fields=['status'])

        with self.captureOnCommitCallbacks(execute=True):
            result = self.api.post(f'/api/v1/trial-registrations/{registration}/payment-status/', {}, format='json')
        self.assertEqual(result.json(), {'status': 'registered'})
        self.assertIn('Тест &lt;ОРТ&gt;', mail.outbox[-1].alternatives[0].content)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'succeeded')
        retry = self.api.post(f'/api/v1/trial-registrations/{registration}/checkout/', {}, format='json')
        self.assertEqual(retry.json(), {'status': 'registered'})
        self.assertEqual(self.fake.count('checkout.sessions.create'), 1)

    @classmethod
    def setUpTestData(cls):
        cls.roles = {name: Role.objects.create(name=name) for name in ['student', 'center', 'admin']}
        cls.city = City.objects.create(name='Бишкек')
        cls.language = Language.objects.create(name='Русский')
        category = Category.objects.create(name='Математика')
        cls.student = cls.make_user('a@test.local', 'student')
        cls.other = cls.make_user('b@test.local', 'student')
        owner = cls.make_user('center@test.local', 'center')
        center = Center.objects.create(owner=owner, city=cls.city, name='Центр', address='Адрес', phone='+996555123456', verification_status='approved')
        teacher = Teacher.objects.create(center=center, full_name='Преподаватель', experience_years=5)
        course = Course.objects.create(center=center, category=category, title='Математика', description='Курс', program=['Алгебра'], moderation_status='approved')
        cls.cohort = Cohort.objects.create(course=course, center=center, teacher=teacher, name='Группа А',
                                           start_date=timezone.localdate() + timedelta(days=7), end_date=timezone.localdate() + timedelta(days=90),
                                           price=12500, capacity=5, learning_format='offline', language=cls.language)
        cls.application = Application.objects.create(student=cls.student, cohort=cls.cohort, status='accepted', contact_name='A',
                                                     contact_phone='+996555111222', price_snapshot='12500.50')

    @classmethod
    def make_user(cls, email, role):
        return User.objects.create_user(email, PASSWORD, full_name='Пользователь ' + email[0].upper(), phone='+996555123456', role=cls.roles[role], city=cls.city)

    def setUp(self):
        self.fake = FakeStripe()
        patcher = mock.patch('core.billing.get_client', side_effect=lambda: self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user=user)
        return self.api

    def webhook(self, event_type, obj, event_id='evt_1', livemode=False, secret=WEBHOOK_SECRET):
        payload = json.dumps({'id': event_id, 'object': 'event', 'livemode': livemode, 'type': event_type, 'data': {'object': obj}})
        return Client(enforce_csrf_checks=True).post(WEBHOOK_URL, payload, content_type='application/json', HTTP_STRIPE_SIGNATURE=signed(payload, secret))

    def pay(self, user=None, application=None, **forged):
        application = application or self.application
        return self.as_user(user or self.student).post(f'/api/v1/applications/{application.id}/payments/', forged, format='json')

    # 1
    def test_two_users_get_two_different_customers(self):
        a, b = billing.ensure_customer(self.student), billing.ensure_customer(self.other)
        self.assertNotEqual(a.stripe_customer_id, b.stripe_customer_id)
        self.assertEqual((a.user_id, b.user_id), (self.student.id, self.other.id))
        self.assertEqual(self.fake.customers_by_id[a.stripe_customer_id].metadata.ort_user_id, str(self.student.id))
        self.assertEqual(self.fake.customers_by_id[a.stripe_customer_id].email, self.student.email)

    def register_and_get_code(self, email):
        data = {'name': 'Новый Ученик', 'phone': '+996555111222', 'email': email, 'password': PASSWORD, 'password2': PASSWORD, 'role': 'student'}
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            response = APIClient().post('/api/v1/auth/register/', data, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertNotIn('password', response.json())
        return re.search(r'(?<!\d)\d{6}(?!\d)', mail.outbox[-1].alternatives[0][0]).group(0)

    # 2
    def test_repeated_email_confirmation_creates_no_duplicates(self):
        code = self.register_and_get_code('new@test.local')
        body = {'email': 'new@test.local', 'code': code, 'password': PASSWORD}
        self.assertEqual(APIClient().post('/api/v1/auth/verify-email/', body, format='json').status_code, 201)
        self.assertEqual(APIClient().post('/api/v1/auth/verify-email/', body, format='json').status_code, 400)
        user = User.objects.get(email='new@test.local')
        billing.create_customer_after_registration(user)
        self.assertEqual(StripeCustomer.objects.filter(user=user).count(), 1)
        self.assertEqual(StripeCustomer.objects.get(user=user).status, 'active')
        self.assertEqual(self.fake.count('customers.create'), 1)

    # 3
    def test_repeated_customer_creation_is_idempotent(self):
        ids = {billing.ensure_customer(self.student).stripe_customer_id for _ in range(3)}
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.fake.count('customers.create'), 1)
        self.assertEqual(StripeCustomer.objects.filter(user=self.student).count(), 1)

    # 4 + 5
    def test_existing_user_gets_customer_on_first_payment_and_checkout_uses_it(self):
        self.assertFalse(StripeCustomer.objects.filter(user=self.student).exists())
        response = self.pay(customer='cus_forged', amount=1, currency='usd')
        self.assertEqual(response.status_code, 201)
        row = StripeCustomer.objects.get(user=self.student, environment='test')
        session = self.fake.sessions[Payment.objects.get().checkout_session_id]
        self.assertEqual(response.json()['url'], session.url)
        self.assertEqual(session.params['customer'], row.stripe_customer_id)
        self.assertEqual(session.params['line_items'][0]['price_data']['unit_amount'], 1250050)
        self.assertEqual(session.params['line_items'][0]['price_data']['currency'], 'kgs')
        self.assertEqual(session.params['metadata']['ort_user_id'], str(self.student.id))
        payment = Payment.objects.get()
        self.assertEqual((payment.user, payment.stripe_customer, payment.application), (self.student, row, self.application))
        # a second click reuses the open session instead of creating another one
        self.assertEqual(self.pay().json()['url'], session.url)
        self.assertEqual(self.fake.count('checkout.sessions.create'), 1)
        # repeated payments of the same user keep the same customer
        second = Application.objects.create(student=self.student, cohort=Cohort.objects.create(
            course=self.cohort.course, center=self.cohort.center, teacher=self.cohort.teacher, name='Группа Б',
            start_date=self.cohort.start_date, end_date=self.cohort.end_date, price=100, capacity=3,
            learning_format='online', language=self.language), status='accepted', contact_name='A', contact_phone='+996555111222', price_snapshot=100)
        self.pay(application=second)
        customers = {call[1]['customer'] for call in self.fake.calls if call[0] == 'checkout.sessions.create'}
        self.assertEqual(customers, {row.stripe_customer_id})

    def test_course_checkout_reuses_saved_request_after_stripe_created_session_but_response_was_lost(self):
        self.fake.lost_checkout_responses = 1
        self.assertEqual(self.pay().status_code, 502)
        payment = Payment.objects.get(application=self.application)
        self.assertIsNone(payment.checkout_session_id)
        self.assertTrue(payment.checkout_request)
        owner = self.cohort.center.owner
        cash = f'/api/v1/center/applications/{self.application.pk}/cash-payment/'
        self.assertEqual(self.as_user(owner).post(cash, {'purpose': 'balance'}, format='json').status_code, 409)

        course = self.cohort.course
        course.title = 'Переименованный курс'
        course.save(update_fields=['title'])
        response = self.pay()
        self.assertEqual(response.status_code, 201, response.content)
        payment.refresh_from_db()
        self.assertEqual(len(self.fake.sessions), 1)
        self.assertEqual(Payment.objects.filter(application=self.application).count(), 1)
        self.assertEqual(response.json()['url'], self.fake.sessions[payment.checkout_session_id].url)

    def test_course_checkout_blocks_new_session_while_open_or_processing_and_reconciles_payment(self):
        self.assertEqual(self.pay().status_code, 201)
        payment = Payment.objects.get(application=self.application)
        session = self.fake.sessions[payment.checkout_session_id]
        payment.status, payment.failure_message = 'failed', 'insufficient_funds'
        payment.save(update_fields=['status', 'failure_message'])
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.as_user(self.student).post(
                f'/api/v1/applications/{self.application.pk}/cancel/', {}, format='json',
            ).status_code, 409)
        self.assertEqual(self.pay().json()['url'], session.url)
        self.fake.checkout_retrieve_errors.append(stripe.APIConnectionError('lookup failed'))
        self.assertEqual(self.pay().status_code, 502)
        session.status = 'complete'
        self.assertEqual(self.pay().status_code, 409)
        session.payment_status, session.payment_intent = 'paid', 'pi_course_verified'
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.pay().status_code, 409)
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'succeeded')
        self.assertEqual(self.fake.count('checkout.sessions.create'), 1)
        self.assertIn('/#/dashboard/student/applications', mail.outbox[-1].alternatives[0].content)

    def test_expired_course_checkout_releases_cash_payment(self):
        self.assertEqual(self.pay().status_code, 201)
        payment = Payment.objects.get(application=self.application)
        session = self.fake.sessions[payment.checkout_session_id]
        event = dict(id=session.id, customer=session.customer, metadata=session.metadata, mode='payment',
                     status='expired', payment_status='unpaid', amount_total=session.amount_total, currency=session.currency)
        self.assertEqual(self.webhook('checkout.session.expired', event).status_code, 200)
        cash = f'/api/v1/center/applications/{self.application.pk}/cash-payment/'
        self.assertEqual(self.as_user(self.cohort.center.owner).post(
            cash, {'purpose': 'balance'}, format='json',
        ).status_code, 201)
        payment.refresh_from_db()
        self.assertEqual(payment.failure_message, 'checkout_expired')
        self.assertEqual(Payment.objects.filter(application=self.application, status='succeeded').count(), 1)

    def test_old_booking_button_cannot_start_a_balance_checkout(self):
        self.application.booking_fee_snapshot = 500
        self.application.save(update_fields=['booking_fee_snapshot'])
        self.cohort.start_date = timezone.localdate()
        self.cohort.save(update_fields=['start_date'])
        self.assertEqual(self.pay(purpose='booking').status_code, 201)
        payment = Payment.objects.get()
        session = self.fake.sessions[payment.checkout_session_id]
        session.status, session.payment_status, session.payment_intent = 'complete', 'paid', 'pi_booking_paid'
        self.assertEqual(self.pay(purpose='booking').status_code, 409)
        self.assertEqual(self.pay(purpose='booking').status_code, 409)
        self.assertEqual(self.fake.count('checkout.sessions.create'), 1)
        self.assertEqual(self.pay(purpose='balance').status_code, 201)
        self.assertEqual(Payment.objects.filter(purpose='balance').count(), 1)

    def test_payment_ledger_lists_both_payment_targets_only_for_admin(self):
        self.assertEqual(self.pay().status_code, 201)
        course_payment = Payment.objects.get()
        trial = TrialTest.objects.create(center=self.cohort.center, title='Сынамык тест',
            starts_at=timezone.now() + timedelta(days=3), capacity=5, address='Бишкек', price=200)
        registration = trial.registrations.create(student=self.other, contact_name='Абитуриент', status='registered')
        trial_payment = registration.payments.create(method='cash', purpose='trial', amount=200,
            currency='KGS', status='succeeded', paid_at=timezone.now(), idempotency_key='ledger-trial')
        url = '/api/v1/admin/payments/'
        self.assertEqual(self.as_user(self.student).get(url).status_code, 403)
        self.assertEqual(self.as_user(self.cohort.center.owner).get(url).status_code, 403)
        administrator = self.make_user('ledger-admin@test.local', 'admin')
        ledger = self.as_user(administrator).get(url).json()
        self.assertEqual([entry['id'] for entry in ledger['payments']], [trial_payment.pk, course_payment.pk])
        self.assertNotIn('checkout_session_id', str(ledger))
        self.assertNotIn(course_payment.checkout_session_id, str(ledger))
        filtered = self.as_user(administrator).get(url, {'purpose': 'trial', 'q': 'Сынамык'}).json()
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['payments'][0]['payer'], self.other.full_name)
        self.assertEqual(self.as_user(administrator).get(url, {'environment': 'test'}).json()['total'], 1)

    # 6
    def test_another_users_customer_or_application_cannot_be_used(self):
        theirs = billing.ensure_customer(self.other)
        self.assertEqual(self.pay(user=self.other).status_code, 404)  # not the owner of the application
        self.assertFalse(Payment.objects.exists())
        response = self.pay(customer=theirs.stripe_customer_id)
        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(self.fake.sessions[Payment.objects.get().checkout_session_id].params['customer'], theirs.stripe_customer_id)
        # a stored Customer whose Stripe metadata points to another user is refused
        mine = StripeCustomer.objects.get(user=self.student)
        self.fake.customers_by_id[mine.stripe_customer_id].metadata.ort_user_id = str(self.other.id)
        Payment.objects.all().delete()
        self.assertEqual(self.pay().status_code, 403)

    def attach_card_via_setup(self, user=None):
        user = user or self.student
        response = self.as_user(user).post('/api/v1/billing/cards/setup/', {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()['url'].startswith('https://checkout.stripe.com/'))
        row = StripeCustomer.objects.get(user=user)
        setup = CardSetup.objects.filter(customer=row).latest('id')
        session = self.fake.sessions[setup.checkout_session_id]
        self.assertEqual((session.params['mode'], session.params['customer']), ('setup', row.stripe_customer_id))
        pm = self.fake.add_card(row.stripe_customer_id, pm_id=f'pm_fake_u{user.id}')
        intent = {'id': f'seti_u{user.id}', 'object': 'setup_intent', 'customer': row.stripe_customer_id, 'payment_method': pm.id,
                  'status': 'succeeded', 'metadata': session.params['setup_intent_data']['metadata']}
        self.assertEqual(self.webhook('setup_intent.succeeded', intent, event_id=f'evt_setup_u{user.id}').status_code, 200)
        return PaymentCard.objects.get(stripe_payment_method_id=pm.id), setup

    # 8
    def test_setup_intent_attaches_card_and_redirect_alone_does_not(self):
        response = self.as_user(self.student).post('/api/v1/billing/cards/setup/', {}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.api.get('/api/v1/billing/cards/').json()['cards'], [])  # nothing until the webhook
        card, setup = self.attach_card_via_setup()
        setup.refresh_from_db()
        self.assertEqual(setup.status, 'succeeded')
        cards = self.as_user(self.student).get('/api/v1/billing/cards/').json()['cards']
        self.assertEqual(cards, [{'id': card.id, 'brand': 'visa', 'last4': '4242', 'expMonth': 12, 'expYear': 2034}])
        self.assertEqual(self.api.delete(f'/api/v1/billing/cards/{card.id}/').status_code, 200)
        card.refresh_from_db()
        self.assertEqual(card.status, 'detached')
        self.assertEqual(self.api.get('/api/v1/billing/cards/').json()['cards'], [])

    def test_setup_failure_is_reported(self):
        self.as_user(self.student).post('/api/v1/billing/cards/setup/', {}, format='json')
        row, setup = StripeCustomer.objects.get(user=self.student), CardSetup.objects.get()
        intent = {'id': 'seti_x', 'customer': row.stripe_customer_id, 'metadata': {'ort_card_setup_id': str(setup.id), 'ort_user_id': str(self.student.id)},
                  'last_setup_error': {'code': 'card_declined', 'message': 'Your card was declined.'}}
        self.webhook('setup_intent.setup_failed', intent)
        self.assertEqual(self.api.get('/api/v1/billing/cards/').json()['setup']['status'], 'failed')

    # 7
    def test_foreign_payment_method_cannot_be_read_or_deleted(self):
        card, _ = self.attach_card_via_setup(self.student)
        self.assertEqual(self.as_user(self.other).get('/api/v1/billing/cards/').json()['cards'], [])
        self.assertEqual(self.api.delete(f'/api/v1/billing/cards/{card.id}/').status_code, 404)
        self.assertEqual(self.fake.count('payment_methods.detach'), 0)
        # even for the owner, a PaymentMethod Stripe reports on another customer is not detached
        theirs = billing.ensure_customer(self.other)
        self.fake.methods[card.stripe_payment_method_id].customer = theirs.stripe_customer_id
        self.assertEqual(self.as_user(self.student).delete(f'/api/v1/billing/cards/{card.id}/').status_code, 403)
        self.assertEqual(self.fake.count('payment_methods.detach'), 0)
        # a webhook cannot move an existing card to another user's customer
        self.webhook('payment_method.attached', {'id': card.stripe_payment_method_id, 'type': 'card', 'customer': theirs.stripe_customer_id,
                                                 'card': {'brand': 'visa', 'last4': '4242', 'exp_month': 1, 'exp_year': 2035}}, event_id='evt_move')
        card.refresh_from_db()
        self.assertEqual(card.customer.user, self.student)

    # 9
    def test_webhook_with_invalid_signature_is_rejected(self):
        self.assertEqual(self.webhook('payment_method.detached', {'id': 'pm_1'}, secret='whsec_wrong').status_code, 400)
        response = Client().post(WEBHOOK_URL, '{}', content_type='application/json')
        self.assertEqual(response.status_code, 400)
        payload = json.dumps({'id': 'evt_old', 'object': 'event', 'livemode': False, 'type': 'x', 'data': {'object': {}}})
        stale = Client().post(WEBHOOK_URL, payload, content_type='application/json', HTTP_STRIPE_SIGNATURE=signed(payload, timestamp=int(time.time()) - 3600))
        self.assertEqual(stale.status_code, 400)
        self.assertFalse(StripeWebhookEvent.objects.exists())

    # 10
    def test_repeated_webhook_is_processed_once_and_payment_is_confirmed_by_webhook_only(self):
        self.pay()
        payment = Payment.objects.get()
        self.assertEqual(payment.status, 'pending')
        session = {'id': payment.checkout_session_id, 'object': 'checkout.session', 'mode': 'payment', 'customer': payment.stripe_customer.stripe_customer_id,
                   'payment_status': 'paid', 'amount_total': 1250050, 'currency': 'kgs', 'payment_intent': 'pi_fake1',
                   'metadata': {'ort_payment_id': str(payment.id), 'ort_user_id': str(self.student.id)}}
        self.assertEqual(self.webhook('checkout.session.completed', session).json()['result'], 'processed')
        self.assertEqual(self.webhook('checkout.session.completed', session).json()['result'], 'duplicate')
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.provider_transaction_id), ('succeeded', 'pi_fake1'))
        self.assertEqual(StripeWebhookEvent.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.student, title='Оплата получена').count(), 1)
        self.assertEqual(self.pay().status_code, 409)  # already paid

    def test_payment_webhook_with_wrong_amount_or_customer_is_ignored(self):
        self.pay()
        payment = Payment.objects.get()
        intent = {'id': 'pi_bad', 'customer': payment.stripe_customer.stripe_customer_id, 'amount': 100, 'amount_received': 100, 'currency': 'kgs',
                  'metadata': {'ort_payment_id': str(payment.id)}}
        self.webhook('payment_intent.succeeded', intent, event_id='evt_a')
        other = billing.ensure_customer(self.other)
        intent.update(amount=1250050, amount_received=1250050, customer=other.stripe_customer_id)
        self.webhook('payment_intent.succeeded', intent, event_id='evt_b')
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'pending')
        intent.update(customer=payment.stripe_customer.stripe_customer_id, last_payment_error={'decline_code': 'insufficient_funds'})
        self.webhook('payment_intent.payment_failed', intent, event_id='evt_c')
        payment.refresh_from_db()
        self.assertEqual((payment.status, payment.failure_message), ('failed', 'insufficient_funds'))
        self.webhook('payment_intent.succeeded', intent, event_id='evt_d')
        payment.refresh_from_db()
        self.assertEqual(payment.status, 'succeeded')

    # 11
    def test_stripe_outage_does_not_break_registration(self):
        self.fake.customer_errors.append(stripe.APIConnectionError('network down'))
        code = self.register_and_get_code('outage@test.local')
        response = APIClient().post('/api/v1/auth/verify-email/', {'email': 'outage@test.local', 'code': code, 'password': PASSWORD}, format='json')
        self.assertEqual(response.status_code, 201)
        row = StripeCustomer.objects.get(user__email='outage@test.local')
        self.assertEqual((row.status, row.stripe_customer_id), ('failed', None))
        self.assertNotIn('network down', row.last_error)

    # 12
    def test_test_and_live_environments_are_isolated(self):
        test_row = billing.ensure_customer(self.student)
        with self.settings(STRIPE_SECRET_KEY='sk_live_unit_only', STRIPE_MODE='test'):
            self.assertFalse(billing.payments_enabled())
            self.assertEqual(self.as_user(self.student).post('/api/v1/billing/cards/setup/', {}, format='json').status_code, 503)
        with self.settings(STRIPE_SECRET_KEY='sk_live_unit_only', STRIPE_MODE='live', STRIPE_ALLOW_LIVE=False):
            self.assertFalse(billing.payments_enabled())
        self.assertEqual(self.webhook('payment_method.detached', {'id': 'pm_1'}, livemode=True).status_code, 400)
        with self.settings(STRIPE_SECRET_KEY='sk_live_unit_only', STRIPE_MODE='live', STRIPE_ALLOW_LIVE=True):
            self.fake.livemode = True
            live_row = billing.ensure_customer(self.student)
        self.assertNotEqual(live_row.pk, test_row.pk)
        self.assertNotEqual(live_row.stripe_customer_id, test_row.stripe_customer_id)
        self.assertEqual({r.environment for r in StripeCustomer.objects.filter(user=self.student)}, {'test', 'live'})
        # a live customer is never used by the test key
        self.fake.livemode = False
        self.assertEqual(billing.ensure_customer(self.student).pk, test_row.pk)
        # a key whose mode does not match the returned customer is refused
        StripeCustomer.objects.filter(user=self.other).delete()
        self.fake.livemode = True
        with self.assertRaises(billing.StripeTemporaryError):
            billing.ensure_customer(self.other)
        self.assertNotEqual(StripeCustomer.objects.get(user=self.other).status, 'active')

    # 13
    def test_failed_customer_creation_can_be_retried_safely(self):
        self.fake.customer_errors.append(stripe.APIConnectionError('timeout'))
        with self.assertRaises(billing.StripeTemporaryError):
            billing.ensure_customer(self.student)
        row = StripeCustomer.objects.get(user=self.student)
        self.assertEqual((row.status, row.attempt), ('failed', 0))  # ambiguous: keep the same idempotency key
        self.fake.customer_errors.append(stripe.InvalidRequestError('bad request', 'email', http_status=400))
        with self.assertRaises(billing.StripeTemporaryError):
            billing.ensure_customer(self.student)
        row.refresh_from_db()
        self.assertEqual(row.attempt, 1)  # definitive rejection: next attempt gets a new key
        row = billing.ensure_customer(self.student)
        self.assertEqual(row.status, 'active')
        keys = [call[2]['idempotency_key'] for call in self.fake.calls if call[0] == 'customers.create']
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[1], keys[2])
        self.assertEqual(StripeCustomer.objects.filter(user=self.student).count(), 1)

    def test_sync_command_retries_pending_customers(self):
        from django.core.management import call_command
        StripeCustomer.objects.create(user=self.student, environment='test', status='failed')
        from io import StringIO
        out = StringIO()
        call_command('sync_stripe_customers', '--all-users', stdout=out)
        self.assertIn('failed 0', out.getvalue())
        self.assertEqual(set(StripeCustomer.objects.values_list('status', flat=True)), {'active'})
        self.assertTrue(StripeCustomer.objects.filter(user=self.other, status='active').exists())

    def test_card_and_payment_endpoints_require_student_role(self):
        owner = User.objects.get(email='center@test.local')
        self.assertEqual(self.as_user(owner).get('/api/v1/billing/cards/').status_code, 403)
        self.assertEqual(APIClient().get('/api/v1/billing/cards/').status_code, 403)
