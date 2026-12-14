import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from core.models import Center, Course, Role, TrialTest, User


class SeedCommandTests(TestCase):
    @override_settings(ADMIN_EMAIL='admin@test.local')
    def test_seed_keeps_accounts_and_ignores_legacy_examples_flag(self):
        student_role = Role.objects.create(name='student')
        account = User.objects.create_user(
            'existing@test.local',
            'Test-Only-Strong-2026!',
            full_name='Существующий пользователь',
            role=student_role,
        )

        with patch.dict(os.environ, {
            'ADMIN_PASSWORD': 'Test-Only-Strong-2026!',
            'SEED_EXAMPLES': '1',
        }):
            call_command('seed', stdout=StringIO())

        self.assertTrue(User.objects.filter(pk=account.pk).exists())
        self.assertEqual(User.objects.count(), 2)
        self.assertEqual(Center.objects.filter(owner__email='admin@test.local').count(), 1)
        self.assertEqual(Center.objects.filter(owner=account).count(), 0)
        self.assertFalse(Course.objects.exists())
        self.assertFalse(TrialTest.objects.exists())
