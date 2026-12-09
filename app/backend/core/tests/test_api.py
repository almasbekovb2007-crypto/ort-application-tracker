from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient
from core.models import (Application, AuditLog, Category, Center, City, Cohort, Course,
    Language, Notification, Payment, Review, Role, Schedule, Teacher, TrialRegistration, TrialTest, User)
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

    def test_course_creation_has_zero_fee_and_pending_moderation(self):
        start=timezone.localdate()+timedelta(days=7)
        data={'title':'Новый курс','description':'Описание нового курса','program':['Алгебра'],'subject':'Математика','name':'Вечерний поток','teacher_ids':[self.teacher.id],'language':'Русский','start':str(start),'end':str(start+timedelta(days=60)),'schedule':'Пн, Ср · 15:00–16:30','price':'15000','fee':3000,'capacity':10,'format':'online','discount':0}
        response=self.as_user(self.owner).post('/api/v1/center/courses/',data,format='json')
        self.assertEqual(response.status_code,201,response.content)
        c=Course.objects.get(pk=response.json()['id']);self.assertEqual(c.moderation_status,'pending')
        g=c.cohorts.get();self.assertEqual(g.booking_fee,0);self.assertEqual(g.teacher.center,self.center);self.assertEqual(g.schedules.count(),2)
        self.assertEqual(list(g.teachers.values_list('id', flat=True)), [self.teacher.id])

    def test_teacher_profiles_and_course_teacher_limits(self):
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
        self.assertEqual(self.as_user(self.owner).post('/api/v1/center/courses/',data,format='json').status_code,400)
        data['is_comprehensive']=True
        response=self.as_user(self.owner).post('/api/v1/center/courses/',data,format='json')
        self.assertEqual(response.status_code,201,response.content)
        course=Course.objects.get(pk=response.json()['id'])
        self.assertEqual(course.cohorts.get().teachers.count(),2)
        data['teacher_ids']=[self.teacher.id,Teacher.objects.get(center=self.center2).id]
        self.assertEqual(self.as_user(self.owner).post(f'/api/v1/center/courses/{course.id}/cohorts/',data,format='json').status_code,400)
        data['is_comprehensive']=False
        self.assertEqual(self.as_user(self.owner).patch(f'/api/v1/center/courses/{course.id}/',data,format='json').status_code,400)

    def test_invalid_schedule_is_rejected(self):
        with self.assertRaises(Exception): services.parse_schedule('понедельник после обеда')
        with self.assertRaises(Exception): services.parse_schedule('Пн · 18:00–17:00')

    def test_password_change_requires_current_password(self):
        self.as_user(self.student)
        self.assertEqual(self.client.post('/api/v1/auth/password/',{'old_password':'wrong','new_password':'Changed-Password-2026!'},format='json').status_code,400)
        self.assertEqual(self.client.post('/api/v1/auth/password/',{'old_password':PASSWORD,'new_password':'Changed-Password-2026!'},format='json').status_code,200)
        self.student.refresh_from_db();self.assertTrue(self.student.check_password('Changed-Password-2026!'))
