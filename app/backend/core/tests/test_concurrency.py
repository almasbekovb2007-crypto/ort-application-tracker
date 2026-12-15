from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import mock
from django.db import close_old_connections, connection, connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone
from core import billing, selectors
from core.models import Application, CatalogRevision, Category, Center, City, Cohort, Course, Language, Payment, Role, Teacher, User
from core.services import decide_application, record_cash_payment
from core.errors import Conflict
from core.tests.test_billing import FakeStripe, TEST_KEYS


class CatalogRevisionTests(TransactionTestCase):
    def test_cached_public_courses_follow_committed_catalog_changes(self):
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL catalog triggers')
        CatalogRevision.objects.get_or_create(pk=1)
        selectors.public_course_descriptions.cache_clear()
        self.addCleanup(selectors.public_course_descriptions.cache_clear)
        owner = User.objects.create_user('catalog@test.local', full_name='Центр', role=Role.objects.create(name='center'))
        center = Center.objects.create(owner=owner, city=City.objects.create(name='Бишкек'),
                                       name='Центр', verification_status='approved')
        course = Course.objects.create(center=center, category=Category.objects.create(name='Математика'),
                                       title='Курс', moderation_status='approved')
        self.assertEqual([course.pk], [item['id'] for item in selectors.course_descriptions(None, None, None)])
        self.assertTrue(selectors.course_descriptions(None, None, None))
        self.assertEqual(1, selectors.public_course_descriptions.cache_info().hits)
        with transaction.atomic():
            Course.objects.filter(pk=course.pk).update(moderation_status='pending')
            self.assertEqual([], selectors.course_descriptions(None, None, None))
            transaction.set_rollback(True)
        self.assertTrue(selectors.course_descriptions(None, None, None))
        Center.objects.filter(pk=center.pk).update(verification_status='rejected')
        self.assertEqual([], selectors.course_descriptions(None, None, None))


class LastSeatConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_two_parallel_accepts_cannot_overbook_one_seat(self):
        roles={n:Role.objects.create(name=n) for n in ['student','center']}
        city=City.objects.create(name='Бишкек');language=Language.objects.create(name='Русский');category=Category.objects.create(name='Математика')
        owner=User.objects.create_user('owner@test.local','test',full_name='Центр',role=roles['center'])
        center=Center.objects.create(owner=owner,city=city,name='Центр',address='Адрес',phone='+996555111222',verification_status='approved')
        teacher=Teacher.objects.create(center=center,full_name='Учитель')
        course=Course.objects.create(center=center,category=category,title='Курс',description='Описание',moderation_status='approved')
        cohort=Cohort.objects.create(course=course,center=center,teacher=teacher,name='Группа',start_date=timezone.localdate(),end_date=timezone.localdate()+timedelta(days=30),price=1000,capacity=1,learning_format='offline',language=language)
        apps=[]
        for i in range(2):
            student=User.objects.create_user(f'student{i}@test.local','test',full_name='Ученик',role=roles['student'])
            apps.append(Application.objects.create(student=student,cohort=cohort,contact_name='Ученик',contact_phone='+996555111222',price_snapshot=1000))
        barrier=Barrier(2)
        def accept(application_id):
            close_old_connections()
            try:
                user=User.objects.select_related('role').get(pk=owner.id)
                barrier.wait(timeout=10)
                try: decide_application(user,application_id,'accepted');return 'accepted'
                except Conflict: return 'full'
            finally: connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(accept,[a.id for a in apps]))
        self.assertCountEqual(results,['accepted','full']);self.assertEqual(Application.objects.filter(status='accepted').count(),1)
        cohort.refresh_from_db();self.assertEqual(cohort.status,'closed')


class CoursePaymentConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_parallel_checkout_requests_and_cash_compete_for_one_course_payment(self):
        student_role = Role.objects.create(name='student')
        center_role = Role.objects.create(name='center')
        city = City.objects.create(name='Бишкек')
        owner = User.objects.create_user('owner@test.local', full_name='Центр', role=center_role)
        center = Center.objects.create(owner=owner, city=city, name='Центр', verification_status='approved')
        teacher = Teacher.objects.create(center=center, full_name='Учитель')
        course = Course.objects.create(center=center, category=Category.objects.create(name='Математика'),
                                       title='Курс', moderation_status='approved')
        cohort = Cohort.objects.create(course=course, center=center, teacher=teacher, name='Поток',
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=7), price=1000,
            capacity=2, learning_format='online', language=Language.objects.create(name='Русский'))
        applications = []
        for index in range(2):
            student = User.objects.create_user(f'student{index}@test.local', full_name='Абитуриент', role=student_role)
            applications.append(Application.objects.create(student=student, cohort=cohort, status='accepted', price_snapshot=1000))
        fake = FakeStripe()

        def race(application, methods):
            barrier = Barrier(len(methods))

            def pay(method):
                close_old_connections()
                try:
                    barrier.wait(timeout=10)
                    if method == 'online':
                        return billing.start_checkout(User.objects.get(pk=application.student_id), application.pk)
                    record_cash_payment(User.objects.get(pk=owner.pk), application.pk, 'balance')
                    return 'cash'
                except Conflict:
                    return 'blocked'
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=len(methods)) as pool:
                return list(pool.map(pay, methods))

        with self.settings(**TEST_KEYS), mock.patch.object(billing, 'get_client', return_value=fake):
            first = race(applications[0], ('online', 'online'))
            self.assertEqual(first[0], first[1])
            self.assertTrue(first[0].startswith('https://checkout.stripe.com/'))
            self.assertEqual(Payment.objects.filter(application=applications[0]).count(), 1)
            self.assertEqual(fake.count('checkout.sessions.create'), 1)

            second = race(applications[1], ('online', 'cash'))
            self.assertEqual(second.count('blocked'), 1)
            payment = Payment.objects.get(application=applications[1])
            self.assertIn(payment.method, ('online', 'cash'))
