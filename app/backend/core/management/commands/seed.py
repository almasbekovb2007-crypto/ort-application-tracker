import os

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import Category, Center, City, Language, Role, User


ROLES = ('student', 'center', 'admin')
CITIES = ('Бишкек', 'Ош', 'Каракол')
LANGUAGES = ('Русский', 'Кыргызский')
CATEGORIES = (
    'Комплексная подготовка',
    'Математика',
    'Химия',
    'Английский язык',
    'Биология',
    'Чтение и грамматика',
)


class Command(BaseCommand):
    help = 'Create required lookup values and the initial administrator.'

    @transaction.atomic
    def handle(self, *args, **options):
        for name in ROLES:
            Role.objects.get_or_create(name=name)

        cities = {name: City.objects.get_or_create(name=name)[0] for name in CITIES}

        for name in LANGUAGES:
            Language.objects.get_or_create(name=name)

        for name in CATEGORIES:
            Category.objects.get_or_create(name=name)

        admin_email = settings.ADMIN_EMAIL
        admin = User.objects.filter(email__iexact=admin_email).first()
        if not admin:
            password = os.environ.get('ADMIN_PASSWORD')
            if not password:
                raise RuntimeError('ADMIN_PASSWORD is required for initial setup.')
            admin = User.objects.create_superuser(
                admin_email,
                password,
                full_name='Администратор',
                city=cities['Бишкек'],
            )
        if admin.role.name != 'admin':
            raise RuntimeError('ADMIN_EMAIL is already used by an account without the admin role.')

        Center.objects.get_or_create(
            owner=admin,
            defaults={
                'city': admin.city or cities['Бишкек'],
                'name': 'Демо-центр администратора',
                'description': 'Тестовый кабинет учебного центра для демонстрации платформы.',
                'address': 'Бишкек',
                'phone': admin.phone or '+996 555 000 000',
                'verification_status': 'approved',
                'mark': 'Б',
            },
        )

        self.stdout.write('Справочники, администратор и его демо-центр готовы; учебные примеры не создаются.')
