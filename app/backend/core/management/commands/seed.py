import json
import os
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from core.models import (Application, AuditLog, Category, Center, City, Cohort, Course,
    Discount, Language, Review, Role, Schedule, Teacher, TrialTest, User)
from core.services import parse_schedule, final_price


class Command(BaseCommand):
    help = 'Idempotently create dictionaries, initial administrator and optional examples.'

    @transaction.atomic
    def handle(self, *args, **options):
        roles = {name: Role.objects.get_or_create(name=name)[0] for name in ['student', 'center', 'admin']}
        cities = {name: City.objects.get_or_create(name=name)[0] for name in ['Бишкек', 'Ош', 'Каракол']}
        languages = {name: Language.objects.get_or_create(name=name)[0] for name in ['Русский', 'Кыргызский']}
        admin_email = os.getenv('ADMIN_EMAIL', 'admin@bagyt.local')
        if not User.objects.filter(email=admin_email).exists():
            password = os.environ.get('ADMIN_PASSWORD')
            if not password: raise RuntimeError('ADMIN_PASSWORD is required for initial setup.')
            User.objects.create_superuser(admin_email, password, full_name='Администратор', city=cities['Бишкек'])
        sample = json.loads(Path(__file__).with_name('examples.json').read_text(encoding='utf-8'))
        categories = {name: Category.objects.get_or_create(name=name)[0] for name in sample['categories']}
        if os.getenv('SEED_EXAMPLES', '0') != '1' or Course.objects.exists():
            self.stdout.write('Справочники готовы; существующие данные и пароли сохранены.')
            return
        center_password = os.environ.get('CENTER_PASSWORD')
        student_password = os.environ.get('STUDENT_PASSWORD')
        if not center_password or not student_password: raise RuntimeError('Set CENTER_PASSWORD and STUDENT_PASSWORD before example seeding.')
        centers = {}
        for i, entry in enumerate(sample['centers'], 1):
            email = 'center@bagyt.local' if i == 1 else f'center{i}@bagyt.local'
            owner = User.objects.filter(email=email).first() or User.objects.create_user(email, center_password, full_name='Представитель ' + entry['name'], phone=entry['phone'], role=roles['center'], city=cities[entry['city']])
            centers[entry['id']] = Center.objects.create(owner=owner, city=cities[entry['city']], name=entry['name'], address=entry['address'], phone=entry['phone'], description=entry['description'], verification_status=entry['status'], color=entry['color'], mark=entry['mark'])
        student = User.objects.filter(email='student@bagyt.local').first() or User.objects.create_user('student@bagyt.local', student_password, full_name='Абитуриент', phone='+996 555 000 000', role=roles['student'], city=cities['Бишкек'], school_name='Школа № 1')
        example = User.objects.create_user('example@bagyt.local', None, full_name='Пример ученика', phone='+996 555 000 010', role=roles['student'], city=cities['Бишкек'])
        today = timezone.localdate()
        for i, item in enumerate(sample['courses']):
            center = centers[item['centerId']]
            course = Course.objects.create(center=center, category=categories[item['subject']], title=item['title'], description=item['description'], program=item['program'], moderation_status='approved', color=item['color'], symbol=item['symbol'])
            for n, group in enumerate(item['cohorts']):
                teacher, _ = Teacher.objects.get_or_create(center=center, full_name=group['teacher'], defaults={'experience_years': group['experience'], 'specialization': item['subject'], 'subjects': [item['subject']]})
                start = today + timedelta(days=7 + i * 2 + n * 3)
                cohort = Cohort.objects.create(course=course, center=center, teacher=teacher, name=group['name'], start_date=start, end_date=start + timedelta(days=120), price=group['price'], booking_fee=0, capacity=group['capacity'], learning_format=group['format'], language=languages[group['language']])
                cohort.teachers.add(teacher)
                Schedule.objects.bulk_create([Schedule(cohort=cohort, day_of_week=day, start_time=begin, end_time=end) for day, begin, end in parse_schedule(group['schedule'])])
                if group.get('discount'): Discount.objects.create(cohort=cohort, percent=group['discount'], valid_from=today, valid_until=today + timedelta(days=14))
                if n == 0 and i < 3:
                    application = Application.objects.create(student=example, cohort=cohort, status='accepted', contact_name=example.full_name, contact_phone=example.phone, price_snapshot=final_price(cohort), comment='Пример данных для знакомства с системой.')
                    Review.objects.create(application=application, rating=5 if i != 1 else 4, review_text='Пример отзыва: понятная программа и удобное расписание занятий.', moderation_status='approved')
        for i, trial in enumerate(sample['trials']):
            starts = timezone.make_aware(datetime.combine(today + timedelta(days=5 + i * 7), datetime.min.time()).replace(hour=10))
            TrialTest.objects.create(center=centers[trial['centerId']], title=trial['title'], description=trial['description'], starts_at=starts, duration_minutes=trial['duration'], capacity=trial['capacity'], price=0, address=trial['address'])
        AuditLog.objects.create(action='examples_seeded', details={'payments_enabled': False})
        self.stdout.write('Добавлены примеры курсов, центров и бесплатных пробных тестов. Пароли находятся в .env.')
