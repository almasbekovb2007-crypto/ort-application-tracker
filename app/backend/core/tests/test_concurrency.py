from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone
from core.models import Application, Category, Center, City, Cohort, Course, Language, Role, Teacher, User
from core.services import decide_application
from core.errors import Conflict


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
