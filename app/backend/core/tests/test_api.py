from datetime import time, timedelta
from decimal import Decimal
from io import BytesIO
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.core import mail
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient
from core.models import (Application, AuditLog, Category, Center, City, Cohort, Course, CourseLesson,
    Language, LessonAttendance, Notification, Payment, Review, Role, Schedule, Teacher, TrialRegistration, TrialTest, User)
from core import services


PASSWORD = 'Test-Only-Strong-2026!'


class AppTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.roles = {name: Role.objects.create(name=name) for name in ['student', 'center', 'admin']}
        cls.city = City.objects.create(name='Бишкек')
        cls.language = Language.objects.create(name='Русский')
        cls.category = Category.objects.create(name='Математика')
        cls.student = cls.make_user('student@test.local', 'student')
        cls.other = cls.make_user('other@test.local', 'student')
        cls.owner = cls.make_user('center@test.local', 'center')
        cls.owner2 = cls.make_user('center2@test.local', 'center')
        cls.admin = cls.make_user('admin@test.local', 'admin')
        cls.center = Center.objects.create(owner=cls.owner, city=cls.city, name='Центр А', address='Адрес А', phone='+996555123456', verification_status='approved')
        cls.center2 = Center.objects.create(owner=cls.owner2, city=cls.city, name='Центр Б', address='Адрес Б', phone='+996555222333', verification_status='approved')
        cls.teacher = Teacher.objects.create(center=cls.center, full_name='Преподаватель', experience_years=5)
        cls.course = Course.objects.create(center=cls.center, category=cls.category, title='Математика', description='Подготовка к тесту', program=['Алгебра'], moderation_status='approved')
        cls.cohort = Cohort.objects.create(course=cls.course, center=cls.center, teacher=cls.teacher, name='Группа А', start_date=timezone.localdate()+timedelta(days=7), end_date=timezone.localdate()+timedelta(days=90), price=10000, capacity=2, learning_format='offline', language=cls.language)
        cls.trial = TrialTest.objects.create(center=cls.center, title='Пробный тест', starts_at=timezone.now()+timedelta(days=5), capacity=1, address='Адрес')

    @classmethod
    def make_user(cls, email, role):
        return User.objects.create_user(email, PASSWORD, full_name='Тестовый пользователь', phone='+996555123456', role=cls.roles[role], city=cls.city)

    def setUp(self): self.client = APIClient()
    def as_user(self, user): self.client.force_authenticate(user=user); return self.client
    def data(self, **extra): return {'cohort_id': self.cohort.id, 'name': 'Имя Тест', 'phone': '+996 555 111 222', 'comment': '', **extra}
    def submit(self, user=None): return self.as_user(user or self.student).post('/api/v1/applications/', self.data(), format='json')
    def accept(self, pk): return self.as_user(self.owner).post(f'/api/v1/center/applications/{pk}/accept/', {}, format='json')

    def test_user_directory_is_paginated_and_restricted_to_admin_workspace(self):
        User.objects.bulk_create([
            User(email=f'paginated{i}@test.local', full_name='Дополнительный абитуриент',
                 role=self.roles['student'], city=self.city)
            for i in range(26)
        ])
        directory = '/api/v1/admin/users/'
        for user in (self.student, self.owner):
            self.assertEqual(self.as_user(user).get(directory).status_code, 403)
        client = self.as_user(self.admin)
        page = client.get(directory, {'page': 2, 'q': 'PAGINATED'}).json()
        self.assertEqual((page['total'], page['page'], page['pages']), (26, 2, 2))
        self.assertEqual([user['email'] for user in page['users']], ['paginated25@test.local'])
        data = client.get('/api/v1/bootstrap/').json()['data']
        self.assertEqual(data['userCount'], 31)
        self.assertEqual([user['id'] for user in data['users']], [self.admin.pk])

    def test_registration_hashes_password_and_forbids_admin(self):
        data = {'name':'Новый Ученик','phone':'+996555111222','email':'new@test.local','password':PASSWORD,'password2':PASSWORD,'role':'student'}
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            response = self.client.post('/api/v1/auth/register/',data,format='json')
        self.assertEqual(response.status_code,202)
        self.assertFalse(User.objects.filter(email=data['email']).exists())
        self.client.logout();data['email']='admin-new@test.local';data['role']='admin'
        self.assertEqual(self.client.post('/api/v1/auth/register/',data,format='json').status_code,400)

    def test_registration_rejects_case_insensitive_duplicate(self):
        data={'name':'Другой','phone':'+996555111222','email':'STUDENT@test.local','password':PASSWORD,'password2':PASSWORD,'role':'student'}
        self.assertEqual(self.client.post('/api/v1/auth/register/',data,format='json').status_code,400)

    def test_registration_requires_email_code_before_account_activation(self):
        data={'name':'Новый ученик','phone':'+996555111222','email':'code@test.local','password':PASSWORD,'password2':PASSWORD,'role':'student'}
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            response=self.client.post('/api/v1/auth/register/',data,format='json')
        self.assertEqual(response.status_code,202);self.assertIsNone(response.json().get('user'));self.assertEqual(len(mail.outbox),1)
        self.assertNotIn('password',response.json())
        self.assertFalse(User.objects.filter(email=data['email']).exists())
        import re
        code=re.search(r'(?<!\d)\d{6}(?!\d)',mail.outbox[-1].alternatives[0][0]).group(0)
        response=self.client.post('/api/v1/auth/verify-email/',{'email':data['email'],'code':code,'password':data['password']},format='json')
        self.assertEqual(response.status_code,201);self.assertTrue(User.objects.get(email=data['email']).email_verified)

    def test_password_reset_requires_matching_confirmation_and_valid_code(self):
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend'):
            response=self.client.post('/api/v1/auth/password-reset/request/',{'email':self.student.email},format='json')
        self.assertEqual(response.status_code,200);self.assertEqual(len(mail.outbox),1)
        import re
        code=re.search(r'(?<!\d)\d{6}(?!\d)',mail.outbox[-1].alternatives[0][0]).group(0)
        invalid_code='000000' if code!='000000' else '000001'
        invalid=self.client.post('/api/v1/auth/password-reset/verify-code/',{'email':self.student.email,'code':invalid_code},format='json')
        self.assertEqual(invalid.status_code,400)
        verified=self.client.post('/api/v1/auth/password-reset/verify-code/',{'email':self.student.email,'code':code},format='json')
        self.assertEqual(verified.status_code,200)
        bad=self.client.post('/api/v1/auth/password-reset/',{'email':self.student.email,'code':code,'password':'New-Strong-Password-2026!','password2':'different'},format='json')
        self.assertEqual(bad.status_code,400);self.assertTrue(self.student.check_password(PASSWORD))
        good=self.client.post('/api/v1/auth/password-reset/',{'email':self.student.email,'code':code,'password':'New-Strong-Password-2026!','password2':'New-Strong-Password-2026!'},format='json')
        self.assertEqual(good.status_code,200);self.student.refresh_from_db();self.assertTrue(self.student.check_password('New-Strong-Password-2026!'))

    def test_login_uses_server_role_and_cookie(self):
        response=self.client.post('/api/v1/auth/login/',{'email':self.student.email,'password':PASSWORD,'role':'admin'},format='json')
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['user']['role'],'student')
        self.assertEqual(self.client.get('/api/v1/me/').status_code,200)
        self.assertEqual(self.client.post('/api/v1/auth/logout/',{},format='json').status_code,200)
        self.assertEqual(self.client.get('/api/v1/me/').status_code,403)

    @override_settings(ADMIN_EMAIL='admin@test.local')
    def test_admin_demo_switch_is_session_scoped_and_independent_of_center_name(self):
        demo_center = Center.objects.create(owner=self.admin, city=self.city,
            name='Центр с изменённым названием', verification_status='approved')
        client = self.client
        self.assertEqual(client.post('/api/v1/auth/login/', {
            'email': self.admin.email, 'password': PASSWORD,
        }, format='json').status_code, 200)
        self.assertTrue(client.get('/api/v1/bootstrap/').json()['session']['canSwitchRole'])
        separate_session = APIClient()
        separate_session.force_login(self.admin)

        changed = client.post('/api/v1/admin/switch-role/', {'role': 'center'}, format='json')
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(client.get('/api/v1/bootstrap/').json()['session']['role'], 'center')
        self.assertEqual(separate_session.get('/api/v1/bootstrap/').json()['session']['role'], 'admin')
        created = client.post('/api/v1/center/teachers/', {
            'full_name': 'Демо-преподаватель', 'experience_years': 2,
            'subjects': ['Математика'], 'description': 'Подготовка к ОРТ.',
        }, format='json')
        self.assertEqual(created.status_code, 201, created.content)
        self.assertTrue(Teacher.objects.filter(center=demo_center, full_name='Демо-преподаватель').exists())
        self.assertEqual(client.patch('/api/v1/me/', {
            'name': 'Переименовано из кабинета', 'city': self.city.name, 'phone': '+996555123456',
        }, format='json').status_code, 200)
        self.assertTrue(client.get('/api/v1/bootstrap/').json()['session']['canSwitchRole'])
        self.assertEqual(client.post('/api/v1/admin/switch-role/', {'role': 'student'}, format='json').status_code, 200)
        self.assertEqual(client.get('/api/v1/bootstrap/').json()['session']['role'], 'student')
        self.assertEqual(client.get('/api/v1/me/').json()['id'], self.admin.pk)
        self.assertEqual(client.post('/api/v1/admin/categories/', {
            'name': 'Недоступная категория',
        }, format='json').status_code, 403)
        self.assertEqual(client.post('/api/v1/admin/switch-role/', {'role': 'admin'}, format='json').status_code, 200)
        self.assertEqual(client.get('/api/v1/bootstrap/').json()['session']['role'], 'admin')

    @override_settings(ADMIN_EMAIL='admin@test.local')
    def test_switcher_rejects_regular_users_and_other_admins(self):
        other_admin = self.make_user('other-admin@test.local', 'admin')
        Center.objects.create(owner=other_admin, city=self.city, name='Демо-центр администратора')
        for user in (self.student, self.owner, other_admin):
            with self.subTest(role=user.role.name):
                client = APIClient()
                client.force_login(user)
                session = client.session
                session['admin_workspace_role'] = 'student'
                session.save()
                workspace = client.get('/api/v1/bootstrap/').json()['session']
                self.assertEqual(workspace['role'], user.role.name)
                self.assertFalse(workspace['canSwitchRole'])
                self.assertEqual(client.post('/api/v1/admin/switch-role/', {
                    'role': 'center',
                }, format='json').status_code, 403)

    def test_center_without_profile_can_complete_it_from_own_account(self):
        owner = self.make_user('older-center@test.local', 'center')
        client = self.as_user(owner)
        initial = client.get('/api/v1/bootstrap/').json()['session']
        self.assertEqual(initial['role'], 'center')
        self.assertIsNone(initial['centerId'])
        details = {'name': 'Профиль центра', 'city': self.city.name, 'phone': '+996555123456',
                   'address': 'Адрес центра', 'description': 'Подготовка к ОРТ'}
        response = client.patch('/api/v1/me/', details, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        center = Center.objects.get(owner=owner)
        self.assertEqual((center.name, center.address, center.verification_status),
                         (details['name'], details['address'], 'pending'))
        workspace = client.get('/api/v1/bootstrap/').json()
        self.assertEqual(workspace['session']['centerId'], center.pk)
        self.assertIn(center.pk, [item['id'] for item in workspace['data']['centers']])
        self.assertNotIn(center.pk, [item['id'] for item in APIClient().get('/api/v1/bootstrap/').json()['data']['centers']])

    def test_regular_student_and_center_keep_their_account_role_in_bootstrap(self):
        student_payload = self.as_user(self.student).get('/api/v1/bootstrap/').json()
        self.assertEqual(student_payload['session']['role'], 'student')
        self.assertFalse(student_payload['session']['canSwitchRole'])
        center_payload = self.as_user(self.owner).get('/api/v1/bootstrap/').json()
        self.assertEqual(center_payload['session']['role'], 'center')
        self.assertIsNotNone(center_payload['session']['centerId'])
        self.assertFalse(center_payload['session']['canSwitchRole'])

    def test_login_and_registration_enforce_csrf_for_anonymous(self):
        c=APIClient(enforce_csrf_checks=True)
        self.assertEqual(c.post('/api/v1/auth/login/',{'email':self.student.email,'password':PASSWORD},format='json').status_code,403)
        self.assertEqual(c.post('/api/v1/auth/register/',{},format='json').status_code,403)
        c.get('/api/v1/auth/csrf/');token=c.cookies['csrftoken'].value
        self.assertEqual(c.post('/api/v1/auth/login/',{'email':self.student.email,'password':PASSWORD},format='json',HTTP_X_CSRFTOKEN=token).status_code,200)
        self.assertEqual(c.post('/api/v1/applications/',self.data(),format='json').status_code,403)

    def test_public_bootstrap_contains_no_private_records(self):
        self.submit();self.client.force_authenticate(user=None)
        payload=self.client.get('/api/v1/bootstrap/').json()
        self.assertIsNone(payload['session']);self.assertEqual(payload['data']['users'],[]);self.assertEqual(payload['data']['applications'],[])
        self.assertEqual(payload['data']['logs'],[]);self.assertEqual(payload['data']['notifications'],[])
        self.assertNotIn('password_hash',str(payload));self.assertNotIn(self.student.email,str(payload))

    def test_application_ignores_forged_identity_and_price(self):
        data=self.data(student_id=self.other.id,status='accepted',price_snapshot='1.00',fee=9000)
        r=self.as_user(self.student).post('/api/v1/applications/',data,format='json')
        self.assertEqual(r.status_code,201)
        a=Application.objects.get(pk=r.json()['id']);self.assertEqual(a.student,self.student);self.assertEqual(a.status,'pending');self.assertEqual(a.price_snapshot,Decimal('10000.00'))
        self.assertEqual(Payment.objects.count(),0)

    def test_duplicate_submission_returns_same_application(self):
        one=self.submit();two=self.submit()
        self.assertEqual(one.status_code,201);self.assertEqual(two.status_code,200);self.assertEqual(one.json()['id'],two.json()['id']);self.assertEqual(Application.objects.count(),1)

    def test_pending_does_not_consume_capacity(self):
        self.submit();self.submit(self.other)
        self.assertEqual(services.accepted_count(self.cohort),0)

    def test_course_attendance_counts_only_confirmed_minutes_and_supports_corrections(self):
        first_id = self.submit().json()['id']
        second_id = self.submit(self.other).json()['id']
        self.accept(first_id)
        self.accept(second_id)
        day = timezone.localdate() - timedelta(days=2)
        self.cohort.start_date = day
        self.cohort.save(update_fields=['start_date'])
        Schedule.objects.create(cohort=self.cohort, day_of_week=day.isoweekday(),
                                start_time=time(9), end_time=time(10, 30))
        route = f'/api/v1/center/cohorts/{self.cohort.pk}/attendance/'
        center = self.as_user(self.owner)
        view = center.get(route, {'date': day.isoformat(), 'start_time': '09:00'}).json()
        self.assertEqual(view['durationMinutes'], 90)
        self.assertEqual({s['status'] for s in view['students']}, {'unmarked'})

        marks = [{'application_id': first_id, 'status': 'attended'},
                 {'application_id': second_id, 'status': 'missed'}]
        lesson = {'date': day.isoformat(), 'start_time': '09:00', 'duration_minutes': 90, 'marks': marks}
        for _ in range(2):
            self.assertEqual(center.post(route, lesson, format='json').status_code, 200)
        self.assertEqual(CourseLesson.objects.count(), 1)
        self.assertEqual(LessonAttendance.objects.count(), 2)

        later = {**lesson, 'start_time': '14:00', 'duration_minutes': 45, 'marks': marks[:1]}
        self.assertEqual(center.post(route, later, format='json').status_code, 200)
        self.assertEqual(self.as_user(self.student).get('/api/v1/bootstrap/').json()['data']['courseAttendance'],
                         {'minutes': 135, 'lessons': 2})
        self.assertEqual(self.as_user(self.other).get('/api/v1/bootstrap/').json()['data']['courseAttendance'],
                         {'minutes': 0, 'lessons': 0})

        corrected = {**lesson, 'marks': [{'application_id': first_id, 'status': 'unmarked'}]}
        updated = self.as_user(self.owner).post(route, corrected, format='json').json()
        self.assertEqual({s['id']: s['status'] for s in updated['students']},
                         {first_id: 'unmarked', second_id: 'missed'})
        self.assertEqual(self.as_user(self.student).get('/api/v1/bootstrap/').json()['data']['courseAttendance'],
                         {'minutes': 45, 'lessons': 1})

        Application.objects.filter(pk=first_id).update(status='cancelled')
        self.assertEqual(self.as_user(self.student).get('/api/v1/bootstrap/').json()['data']['courseAttendance'],
                         {'minutes': 45, 'lessons': 1})

    def test_course_attendance_checks_ownership_enrollment_and_lesson_dates(self):
        accepted_id = self.submit().json()['id']
        pending_id = self.submit(self.other).json()['id']
        self.accept(accepted_id)
        day = timezone.localdate() - timedelta(days=2)
        self.cohort.start_date = day
        self.cohort.save(update_fields=['start_date'])
        route = f'/api/v1/center/cohorts/{self.cohort.pk}/attendance/'
        mark = {'application_id': accepted_id, 'status': 'attended'}
        details = {'date': day.isoformat(), 'start_time': '09:00', 'duration_minutes': 60, 'marks': [mark]}
        self.assertEqual(self.as_user(self.student).post(route, details, format='json').status_code, 403)
        self.assertEqual(self.as_user(self.owner2).get(route).status_code, 404)
        self.assertEqual(self.as_user(self.owner2).post(route, details, format='json').status_code, 404)

        center = self.as_user(self.owner)
        for invalid in (
            {'date': (day - timedelta(days=1)).isoformat()},
            {'date': (timezone.localdate() + timedelta(days=1)).isoformat()},
            {'duration_minutes': 0},
            {'marks': [mark, mark]},
            {'marks': [mark, {'application_id': pending_id, 'status': 'attended'}]},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(center.post(route, {**details, **invalid}, format='json').status_code, 400)
        self.assertFalse(CourseLesson.objects.exists())

        view = center.get(route, {'date': day.isoformat()}).json()
        self.assertEqual([student['id'] for student in view['students']], [accepted_id])

    def test_owner_can_accept_and_cannot_overbook(self):
        self.cohort.capacity=1;self.cohort.save()
        first=self.submit().json()['id'];second=self.submit(self.other).json()['id']
        self.assertEqual(self.accept(first).status_code,200);self.assertEqual(self.accept(second).status_code,409)
        self.cohort.refresh_from_db();self.assertEqual(self.cohort.status,'closed');self.assertTrue(self.cohort.auto_closed)
        self.assertEqual(Application.objects.filter(status='accepted').count(),1)

    def test_repeated_accept_does_not_take_second_seat(self):
        pk=self.submit().json()['id'];self.accept(pk);self.assertEqual(self.accept(pk).status_code,200)
        self.assertEqual(services.accepted_count(self.cohort),1)

    def test_other_center_cannot_accept_or_read_application(self):
        pk=self.submit().json()['id']
        response=self.as_user(self.owner2).post(f'/api/v1/center/applications/{pk}/accept/',{},format='json')
        self.assertEqual(response.status_code,404)
        self.assertEqual(self.client.get('/api/v1/bootstrap/').json()['data']['applications'],[])

    def test_student_cannot_accept_application(self):
        pk=self.submit().json()['id']
        self.assertEqual(self.as_user(self.student).post(f'/api/v1/center/applications/{pk}/accept/',{},format='json').status_code,403)

    def test_other_student_cannot_cancel_or_see_application(self):
        pk=self.submit().json()['id']
        self.assertEqual(self.as_user(self.other).post(f'/api/v1/applications/{pk}/cancel/',{},format='json').status_code,404)
        self.assertEqual(self.client.get('/api/v1/bootstrap/').json()['data']['applications'],[])

    def test_cancel_releases_last_seat_and_reopens_only_auto_closed(self):
        self.cohort.capacity=1;self.cohort.save();pk=self.submit().json()['id'];self.accept(pk)
        self.assertEqual(self.as_user(self.student).post(f'/api/v1/applications/{pk}/cancel/',{},format='json').status_code,200)
        self.cohort.refresh_from_db();self.assertEqual(self.cohort.status,'open');self.assertEqual(services.accepted_count(self.cohort),0)
        self.assertEqual(self.client.post(f'/api/v1/applications/{pk}/cancel/',{},format='json').status_code,200)

    def test_manually_closed_cohort_stays_closed_after_cancellation(self):
        pk=self.submit().json()['id'];self.accept(pk)
        self.as_user(self.owner).post(f'/api/v1/center/cohorts/{self.cohort.id}/close/',{},format='json')
        self.as_user(self.student).post(f'/api/v1/applications/{pk}/cancel/',{},format='json')
        self.cohort.refresh_from_db();self.assertEqual(self.cohort.status,'closed');self.assertFalse(self.cohort.auto_closed)

    def test_reapplication_reuses_cancelled_row(self):
        pk=self.submit().json()['id'];self.as_user(self.student).post(f'/api/v1/applications/{pk}/cancel/',{},format='json')
        self.assertEqual(self.submit().json()['id'],pk);self.assertEqual(Application.objects.count(),1)

    def test_closed_or_unapproved_cohort_cannot_receive_application(self):
        self.course.moderation_status='pending';self.course.save();self.assertEqual(self.submit().status_code,409)
        self.course.moderation_status='approved';self.course.save();self.cohort.status='closed';self.cohort.save();self.assertEqual(self.submit().status_code,409)

    def test_review_requires_accepted_own_application_and_moderation(self):
        pk=self.submit().json()['id'];route=f'/api/v1/applications/{pk}/review/'
        data={'rating':5,'text':'Понятные занятия и удобное расписание.'}
        self.assertEqual(self.as_user(self.student).post(route,data,format='json').status_code,409)
        self.accept(pk);self.assertEqual(self.as_user(self.other).post(route,data,format='json').status_code,404)
        r=self.as_user(self.student).post(route,data,format='json');self.assertEqual(r.status_code,201)
        self.assertEqual(self.client.post(route,data,format='json').status_code,409)
        review=Review.objects.get(pk=r.json()['id']);self.assertEqual(review.moderation_status,'pending')
        self.client.force_authenticate(user=None);self.assertEqual(self.client.get('/api/v1/bootstrap/').json()['data']['reviews'],[])
        self.as_user(self.admin).post(f'/api/v1/admin/reviews/{review.id}/approve/',{},format='json')
        self.client.force_authenticate(user=None);payload=self.client.get('/api/v1/bootstrap/').json()['data'];self.assertEqual(len(payload['reviews']),1);self.assertEqual(payload['courses'][0]['rating'],5)

    def test_trial_capacity_idempotency_cancellation_and_reapplication(self):
        route=f'/api/v1/trial-tests/{self.trial.id}/registrations/'
        data={'name':'Имя Тест','phone':'+996555111222'}
        r=self.as_user(self.student).post(route,data,format='json');self.assertEqual(r.status_code,201)
        self.assertEqual(self.client.post(route,data,format='json').status_code,200)
        self.assertEqual(self.as_user(self.other).post(route,data,format='json').status_code,409)
        cancel=f'/api/v1/trial-registrations/{r.json()["id"]}/cancel/'
        self.assertEqual(self.client.post(cancel,{},format='json').status_code,404)
        self.as_user(self.student).post(cancel,{},format='json')
        again=self.client.post(route,data,format='json');self.assertEqual(again.json()['id'],r.json()['id']);self.assertEqual(TrialRegistration.objects.count(),1)

    def test_trial_outcome_requires_center_owner_and_finished_test(self):
        registration = TrialRegistration.objects.create(
            trial_test=self.trial, student=self.student, contact_name='Ученик',
            contact_phone='+996555123456')
        base = f'/api/v1/center/trial-tests/{self.trial.pk}/participants/'
        url = base + f'{registration.pk}/outcome/'
        result = {'outcome': 'publish', 'score': 0, 'feedback': 'Повторите дроби.'}
        self.assertEqual(self.as_user(self.student).post(url, result).status_code, 403)
        self.assertEqual(self.client.post(f'/api/v1/trial-registrations/{registration.pk}/outcome/', result).status_code, 404)
        self.assertEqual(self.as_user(self.owner2).get(base).status_code, 404)
        self.assertEqual(self.client.post(url, result).status_code, 404)
        self.assertEqual(self.as_user(self.owner).post(url, result).status_code, 409)
        self.trial.starts_at = timezone.now() - timedelta(days=1)
        self.trial.subject = 'Математика'
        self.trial.save(update_fields=['starts_at', 'subject'])
        self.assertEqual(self.client.post(url, {'outcome': 'attended'}).json()['status'], 'attended')
        self.assertIsNone(self.as_user(self.student).get('/api/v1/me/trial-results/').json()['outcomes'][0]['result'])
        self.assertEqual(self.as_user(self.owner).post(url, {'outcome': 'publish'}).status_code, 400)
        self.assertEqual(self.client.post(url, result).status_code, 200)
        saved = self.as_user(self.student).get('/api/v1/bootstrap/').json()['data']['trialRegistrations'][0]
        self.assertEqual((saved['status'], saved['result']['score'], saved['result']['subject']), ('attended', 0, 'Математика'))
        self.assertEqual(saved['result']['feedback'], result['feedback'])
        self.assertEqual(self.as_user(self.other).get('/api/v1/me/trial-results/').json()['outcomes'], [])

    def test_missed_trial_and_general_result_rules(self):
        self.trial.starts_at = timezone.now() - timedelta(hours=5)
        self.trial.result_format = 'general'
        self.trial.save(update_fields=['starts_at', 'result_format'])
        registration = TrialRegistration.objects.create(
            trial_test=self.trial, student=self.student, contact_name='Ученик',
            contact_phone='+996555123456', status='pending_payment')
        base = f'/api/v1/center/trial-tests/{self.trial.pk}/participants/'
        url = base + f'{registration.pk}/outcome/'
        client = self.as_user(self.owner)
        self.assertEqual(client.get(base).json()['participants'], [])
        self.assertEqual(client.post(url, {'outcome': 'missed'}).status_code, 409)
        registration.status = 'registered'
        registration.save(update_fields=['status'])
        self.assertEqual(client.post(url, {'outcome': 'missed'}).json()['status'], 'missed')
        scores = {'math': 70, 'analogy': 0, 'reading': 90, 'grammar': 50}
        publish = {'outcome': 'publish', 'section_scores': scores, 'feedback': 'Грамматика: согласование.'}
        self.assertEqual(client.post(url, publish).status_code, 409)
        self.assertEqual(client.post(url, {'outcome': 'attended'}).status_code, 200)
        self.assertEqual(client.post(url, {'outcome': 'publish', 'score': 100}).status_code, 400)
        self.assertEqual(client.post(url, {**publish, 'section_scores': {'math': 70}}).status_code, 400)
        self.assertEqual(client.post(url, {**publish, 'section_scores': {**scores, 'extra': 1}}).status_code, 400)
        result = client.post(url, publish).json()['result']
        self.assertEqual(result['sectionScores'], scores)
        self.assertEqual(result['totalScore'], 210)
        self.assertEqual(client.post(url, {'outcome': 'missed'}).status_code, 409)
        self.assertEqual(client.patch(f'/api/v1/center/trial-tests/{self.trial.pk}/result-format/',
                                      {'result_format': 'subject', 'subject': 'Физика'}).status_code, 409)
        self.assertEqual(self.as_user(self.student).post(f'/api/v1/trial-registrations/{registration.pk}/cancel/', {}).status_code, 409)

    def test_old_self_report_is_not_a_result_from_the_center(self):
        registration = TrialRegistration.objects.create(
            trial_test=self.trial, student=self.student, contact_name='Ученик', contact_phone='+996555123456',
            status='attended', score=179, result_subject='Математика')
        result = self.as_user(self.student).get('/api/v1/me/trial-results/').json()['outcomes'][0]
        self.assertEqual(result, {'id': registration.pk, 'status': 'registered', 'result': None})
        data = self.as_user(self.owner).get('/api/v1/bootstrap/').json()['data']
        self.assertEqual(data['centerTrialAttendance'][str(self.trial.pk)], {'booked': 1, 'attended': 0})

    def test_trial_excel_bulk_publish_is_atomic_and_matches_duplicate_names(self):
        self.trial.starts_at = timezone.now() - timedelta(days=1)
        self.trial.result_format = 'general'
        self.trial.save(update_fields=['starts_at', 'result_format'])
        registrations = [TrialRegistration.objects.create(
            trial_test=self.trial, student=u, contact_name='=Одинаковое имя',
            contact_phone='+996555123456') for u in (self.student, self.other)]
        url = f'/api/v1/center/trial-tests/{self.trial.pk}/results-file/'
        self.assertEqual(self.as_user(self.student).get(url).status_code, 403)
        self.assertEqual(self.as_user(self.owner2).get(url).status_code, 404)
        client = self.as_user(self.owner)
        export = client.get(url)
        self.assertEqual(export.status_code, 200)
        workbook = load_workbook(BytesIO(b''.join(export.streaming_content)))
        sheet = workbook.active
        self.assertEqual([sheet.cell(6, i).value for i in range(3, 8)],
                         ['Математика', 'Аналогии', 'Чтение и понимание', 'Грамматика', 'Общий балл'])
        self.assertTrue(sheet.column_dimensions['I'].hidden)
        self.assertEqual(sheet['B7'].data_type, 's')
        self.assertTrue(sheet['G7'].value.startswith('=IF(COUNT(C7:F7)=4,SUM(C7:F7)'))
        # Sorting the full rows must keep each set of marks with the right participant.
        token = sheet['I7'].value
        sheet['I7'], sheet['I8'] = sheet['I8'].value, token
        for col, score in zip('CDEF', (0, 35, 20, 15)):
            sheet[f'{col}7'] = score
        sheet['H7'] = 'Повторить грамматику.'
        sheet['C8'] = 10

        def upload():
            buffer = BytesIO()
            workbook.save(buffer)
            return client.post(url, {'file': SimpleUploadedFile('results.xlsx', buffer.getvalue())}, format='multipart')

        rejected = upload()
        self.assertEqual(rejected.status_code, 400)
        self.assertIn('Строка 8', rejected.json()['error']['fields'][0])
        self.assertFalse(TrialRegistration.objects.filter(pk__in=[r.pk for r in registrations],
                                                          result_published_at__isnull=False).exists())
        sheet['C8'] = None
        grade = upload()
        self.assertEqual(grade.status_code, 200, grade.content)
        self.assertEqual(grade.json(), {'published': 1, 'missed': 1, 'unchanged': 0})
        self.assertEqual(upload().json(), {'published': 0, 'missed': 0, 'unchanged': 2})
        missed, passed = registrations
        missed.refresh_from_db()
        passed.refresh_from_db()
        self.assertEqual((missed.status, passed.result_total), ('missed', 70))
        self.assertEqual(passed.section_scores['math'], 0)
        self.assertEqual(passed.result_feedback, 'Повторить грамматику.')
        sheet['D7'] = 40
        self.assertEqual(upload().status_code, 400)  # A stale file cannot overwrite a newer grade.

    def test_trial_excel_subject_blank_preserves_published_result(self):
        self.trial.starts_at = timezone.now() - timedelta(days=1)
        self.trial.subject = 'Биология'
        self.trial.save(update_fields=['starts_at', 'subject'])
        registration = TrialRegistration.objects.create(
            trial_test=self.trial, student=self.student, contact_name='Ученик', contact_phone='+996555123456')
        client = self.as_user(self.owner)
        base = f'/api/v1/center/trial-tests/{self.trial.pk}/'
        result = client.post(base + f'participants/{registration.pk}/outcome/', {'outcome': 'publish', 'score': 60})
        self.assertEqual(result.status_code, 200)
        workbook = load_workbook(BytesIO(b''.join(client.get(base + 'results-file/').streaming_content)))
        sheet = workbook.active
        self.assertEqual([sheet.cell(6, i).value for i in range(2, 6)],
                         ['Имя участника', 'Балл', 'Рекомендации', 'Код строки'])
        self.assertEqual(sheet['C7'].value, 60)
        sheet['C7'] = None
        buffer = BytesIO()
        workbook.save(buffer)
        response = client.post(base + 'results-file/',
            {'file': SimpleUploadedFile('results.xlsx', buffer.getvalue())}, format='multipart')
        self.assertEqual(response.json(), {'published': 0, 'missed': 0, 'unchanged': 1})
        registration.refresh_from_db()
        self.assertEqual(registration.score, 60)

    def test_user_blocking_requires_admin_and_disables_login(self):
        route=f'/api/v1/users/{self.student.id}/block/'
        self.assertEqual(self.as_user(self.owner).post(route,{},format='json').status_code,403)
        self.assertEqual(self.as_user(self.admin).post(route,{},format='json').status_code,200)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post('/api/v1/auth/login/',{'email':self.student.email,'password':PASSWORD},format='json').status_code,403)

    def test_non_admin_cannot_moderate_or_manage_categories(self):
        self.assertEqual(self.as_user(self.owner).post(f'/api/v1/admin/courses/{self.course.id}/approve/',{},format='json').status_code,403)
        self.assertEqual(self.client.post('/api/v1/admin/categories/',{'name':'Физика'},format='json').status_code,403)

    def test_moderation_requires_rejection_reason(self):
        route=f'/api/v1/admin/courses/{self.course.id}/reject/'
        self.assertEqual(self.as_user(self.admin).post(route,{},format='json').status_code,400)
        self.assertEqual(self.client.post(route,{'reason':'Дополните программу'},format='json').status_code,200)
        self.assertTrue(Notification.objects.filter(user=self.owner).exists())

    def test_categories_in_use_cannot_be_deleted(self):
        self.assertEqual(self.as_user(self.admin).delete(f'/api/v1/admin/categories/{self.category.id}/').status_code,409)

    def test_unknown_payment_routes_do_not_exist_and_payments_disabled_without_keys(self):
        self.as_user(self.student)
        for route in ['/api/v1/payments/','/api/v1/payments/freedom-pay/callback/']:
            self.assertEqual(self.client.post(route,{},format='json').status_code,404)
        application=Application.objects.create(student=self.student,cohort=self.cohort,status='accepted',contact_name='Имя',contact_phone='+996555111222',price_snapshot=100)
        with self.settings(STRIPE_SECRET_KEY=''):
            self.assertEqual(self.client.post(f'/api/v1/applications/{application.id}/payments/',{},format='json').status_code,503)
            self.assertFalse(self.client.get('/api/v1/health/').json()['payments_enabled'])
        self.assertEqual(Payment.objects.count(),0)

    def test_profile_cannot_change_verified_email(self):
        values={'name':'Новое Имя','phone':'+996555111222','email':'hijack@test.local','city':'Бишкек'}
        self.assertEqual(self.as_user(self.student).patch('/api/v1/me/',values,format='json').status_code,400)
        self.student.refresh_from_db();self.assertEqual(self.student.email,'student@test.local')
        values['email']=self.student.email
        self.assertEqual(self.client.patch('/api/v1/me/',values,format='json').status_code,200)

    def test_notification_is_private(self):
        notification=Notification.objects.create(user=self.student,title='Личное',message='Сообщение')
        self.assertEqual(self.as_user(self.other).post(f'/api/v1/notifications/{notification.id}/read/',{},format='json').status_code,404)
        self.assertEqual(self.as_user(self.student).post(f'/api/v1/notifications/{notification.id}/read/',{},format='json').status_code,200)

    def test_course_creation_saves_booking_fee_and_pending_moderation(self):
        start=timezone.localdate()+timedelta(days=7)
        data={'title':'Новый курс','description':'Описание нового курса','program':['Алгебра'],'subject':'Математика','name':'Вечерний поток','teacher_ids':[self.teacher.id],'language':'Русский','start':str(start),'end':str(start+timedelta(days=60)),'schedule':'Пн, Ср · 15:00–16:30','price':'15000','booking_fee':'500','booking_fee_mode':'fixed','capacity':10,'format':'online','discount':0}
        response=self.as_user(self.owner).post('/api/v1/center/courses/',data,format='json')
        self.assertEqual(response.status_code,201,response.content)
        c=Course.objects.get(pk=response.json()['id']);self.assertEqual(c.moderation_status,'pending')
        g=c.cohorts.get();self.assertEqual(g.booking_fee,500);self.assertEqual(g.booking_fee_mode,'fixed');self.assertEqual(g.teacher.center,self.center);self.assertEqual(g.schedules.count(),2)
        self.assertEqual(list(g.teachers.values_list('id', flat=True)), [self.teacher.id])

    def test_percentage_booking_is_snapshotted_with_application(self):
        self.cohort.booking_fee=10;self.cohort.booking_fee_mode='percent';self.cohort.save()
        response=self.submit()
        self.assertEqual(response.status_code,201)
        application=Application.objects.get(pk=response.json()['id'])
        self.assertEqual(application.price_snapshot,Decimal('10000.00'))
        self.assertEqual(application.booking_fee_snapshot,Decimal('1000.00'))

    def test_center_can_record_booking_paid_in_cash(self):
        self.cohort.booking_fee=500;self.cohort.save()
        application_id=self.submit().json()['id'];self.accept(application_id)
        response=self.as_user(self.owner).post(f'/api/v1/center/applications/{application_id}/cash-payment/',{'purpose':'booking'},format='json')
        self.assertEqual(response.status_code,201,response.content)
        self.assertEqual(response.json()['amount'],'500.00')
        self.assertEqual(Payment.objects.get(application_id=application_id).method,'cash')
        student_data=self.as_user(self.student).get('/api/v1/bootstrap/').json()['data']['applications'][0]
        self.assertTrue(student_data['bookingPaid'])

    def test_teacher_profiles_and_course_teacher_selection(self):
        teacher_data={'full_name':'Другой преподаватель','experience_years':7,'subjects':['Математика','Физика'],'description':'Готовит к ОРТ.'}
        self.assertEqual(self.as_user(self.owner2).post('/api/v1/center/teachers/',teacher_data,format='json').status_code,201)
        response=self.as_user(self.owner).post('/api/v1/center/teachers/',teacher_data,format='json')
        self.assertEqual(response.status_code,201,response.content)
        teacher_id=response.json()['id']
        self.assertEqual(self.as_user(self.owner2).patch(f'/api/v1/center/teachers/{teacher_id}/',teacher_data,format='json').status_code,404)
        teacher_data['description']='Обновлённое описание.'
        self.assertEqual(self.as_user(self.owner).patch(f'/api/v1/center/teachers/{teacher_id}/',teacher_data,format='json').status_code,200)
        self.assertEqual(Teacher.objects.get(pk=teacher_id).description,teacher_data['description'])
        self.assertEqual(next(t for t in self.as_user(self.owner).get('/api/v1/bootstrap/').json()['data']['teachers'] if t['id']==teacher_id)['description'],teacher_data['description'])
        start=timezone.localdate()+timedelta(days=7)
        data={'title':'Комплекс','description':'Несколько предметов','program':['Алгебра','Физика'],'subject':'Математика',
            'name':'Поток','teacher_ids':[self.teacher.id,teacher_id],'language':'Русский','start':str(start),
            'end':str(start+timedelta(days=60)),'schedule':'Пн, Ср · 15:00–16:30','price':'15000',
            'capacity':10,'format':'online','discount':0}
        response=self.as_user(self.owner).post('/api/v1/center/courses/',data,format='json')
        self.assertEqual(response.status_code,201,response.content)
        course=Course.objects.get(pk=response.json()['id'])
        self.assertEqual(course.cohorts.get().teachers.count(),2)
        data['teacher_ids']=[self.teacher.id,Teacher.objects.get(center=self.center2).id]
        self.assertEqual(self.as_user(self.owner).post(f'/api/v1/center/courses/{course.id}/cohorts/',data,format='json').status_code,400)
        self.assertEqual(self.as_user(self.owner).patch(f'/api/v1/center/courses/{course.id}/',data,format='json').status_code,200)
        group = course.cohorts.get()
        data['teacher_ids'] = [teacher_id]
        response = self.as_user(self.owner).patch(f'/api/v1/center/cohorts/{group.id}/', data, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(group.teachers.values_list('pk', flat=True)), [teacher_id])

    def test_invalid_schedule_is_rejected(self):
        with self.assertRaises(Exception): services.parse_schedule('понедельник после обеда')
        with self.assertRaises(Exception): services.parse_schedule('Пн · 18:00–17:00')

    def test_password_change_requires_current_password(self):
        self.as_user(self.student)
        self.assertEqual(self.client.post('/api/v1/auth/password/',{'old_password':'wrong','new_password':'Changed-Password-2026!'},format='json').status_code,400)
        self.assertEqual(self.client.post('/api/v1/auth/password/',{'old_password':PASSWORD,'new_password':'Changed-Password-2026!'},format='json').status_code,200)
        self.student.refresh_from_db();self.assertTrue(self.student.check_password('Changed-Password-2026!'))
