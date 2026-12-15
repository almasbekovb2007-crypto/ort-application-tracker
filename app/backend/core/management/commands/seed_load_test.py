import json
import os
from datetime import time, timedelta

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from core.models import Application, Category, Center, City, Cohort, Course, Language, Role, Schedule, Teacher, TrialTest, User


class Command(BaseCommand):
    help = 'Create the 100,000-account fixture on a fresh load-test database.'

    def handle(self, **options):
        if os.getenv('BAGYT_LOAD_TEST') != '1' or not connection.settings_dict['NAME'].startswith('bagyt_load_'):
            raise CommandError('Run this command only in a separate bagyt_load_ database.')
        if User.objects.count() != 1 or Course.objects.exists():
            raise CommandError('The load-test database must contain only the initial administrator.')
        with transaction.atomic():
            manifest = self.seed()
        with connection.cursor() as cursor:
            cursor.execute('ANALYZE')
        self.stdout.write(json.dumps(manifest))

    def seed(self):
        today = timezone.localdate()
        now = timezone.now()
        city = City.objects.get(name='Бишкек')
        category = Category.objects.get(name='Математика')
        language = Language.objects.get(name='Русский')
        roles = {role.name: role for role in Role.objects.all()}
        admin = User.objects.get(email=settings.ADMIN_EMAIL)

        owners = User.objects.bulk_create([
            User(email=f'center-{i:02d}@load.invalid', full_name=f'Учебный центр {i:02d}',
                 role=roles['center'], city=city, password='!')
            for i in range(1, 41)
        ])
        centers = Center.objects.bulk_create([
            Center(owner=owner, city=city, name=owner.full_name, address='Бишкек, тестовый адрес',
                   description='Подготовка к ОРТ для нагрузочной проверки.', verification_status='approved')
            for owner in owners
        ])
        teachers = Teacher.objects.bulk_create([
            Teacher(center=center, full_name=f'Преподаватель {i + 1}', specialization='Математика', experience_years=5)
            for i, center in enumerate(centers)
        ])
        courses = Course.objects.bulk_create([
            Course(center=teacher.center, category=category, title=f'Математика · курс {i * 6 + j + 1}',
                   description='Разбор программы ОРТ и практические задания.',
                   program=['Геометрия', 'Алгебра', 'Практика'], moderation_status='approved')
            for i, teacher in enumerate(teachers) for j in range(6)
        ])
        cohorts = Cohort.objects.bulk_create([
            Cohort(course=course, center=course.center, teacher=teachers[i // 6], name=f'Поток {j + 1}',
                   start_date=today + timedelta(days=7), end_date=today + timedelta(days=67),
                   language=language, learning_format='offline' if j == 0 else 'online',
                   price=4500, booking_fee=500, capacity=40)
            for i, course in enumerate(courses) for j in range(2)
        ])
        Schedule.objects.bulk_create([
            Schedule(cohort=cohort, day_of_week=day, start_time=time(14), end_time=time(15, 30))
            for cohort in cohorts for day in (1, 3, 5)
        ])
        TrialTest.objects.bulk_create([
            TrialTest(center=center, title=f'Пробный ОРТ {i + 1}', subject='Математика',
                      starts_at=now + timedelta(days=15), duration_minutes=120, capacity=30, address='Бишкек')
            for i, center in enumerate(centers)
        ])
        student_count = 100_000 - 1 - len(owners)
        for start in range(0, student_count, 2000):
            User.objects.bulk_create([
                User(email=f'student-{i:06d}@load.invalid', full_name=f'Абитуриент {i}',
                     role=roles['student'], city=city, password='!')
                for i in range(start, min(start + 2000, student_count))
            ])
        concurrent_students = list(User.objects.filter(role=roles['student']).order_by('pk')[:500])
        Application.objects.bulk_create([
            Application(student=student, cohort=cohorts[(i + 1) % len(cohorts)], status='accepted',
                        contact_name=student.full_name, contact_phone='+996555000000', price_snapshot=4500,
                        booking_fee_snapshot=500)
            for i, student in enumerate(concurrent_students)
        ])
        return {
            'accounts': User.objects.count(), 'courses': len(courses), 'cohorts': len(cohorts),
            'centers': len(centers), 'trials': len(centers), 'initialApplications': len(concurrent_students),
            'adminSession': self.session(admin),
            'students': [
                {'session': self.session(student), 'cohort': cohorts[i % len(cohorts)].pk}
                for i, student in enumerate(concurrent_students)
            ],
        }

    @staticmethod
    def session(user):
        session = SessionStore()
        session[SESSION_KEY] = str(user.pk)
        session[BACKEND_SESSION_KEY] = 'django.contrib.auth.backends.ModelBackend'
        session[HASH_SESSION_KEY] = user.get_session_auth_hash()
        session.create()
        return session.session_key
