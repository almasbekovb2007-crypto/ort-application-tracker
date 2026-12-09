from django.core.management.base import BaseCommand, CommandError

from core import billing
from core.models import StripeCustomer, User


class Command(BaseCommand):
    help = ('Retry creation of pending/failed Stripe Customers of the current Stripe mode. '
            'With --all-users also creates Customers for verified users that have none yet.')

    def add_arguments(self, parser):
        parser.add_argument('--all-users', action='store_true')

    def handle(self, *args, **options):
        try:
            environment = billing.current_environment()
        except billing.PaymentsUnavailable:
            raise CommandError('Stripe is not configured for this environment.')
        users = User.objects.filter(stripe_customers__environment=environment,
                                    stripe_customers__status__in=['pending', 'failed'])
        if options['all_users']:
            linked = StripeCustomer.objects.filter(environment=environment, status='active').values('user_id')
            users = User.objects.filter(email_verified=True, is_blocked=False).exclude(pk__in=linked)
        created = failed = 0
        for user in users.distinct().order_by('pk').iterator():
            try:
                billing.ensure_customer(user)
                created += 1
            except Exception as error:  # keep going; each failure is recorded on its row
                failed += 1
                self.stderr.write(f'user {user.pk}: {type(error).__name__}')
        self.stdout.write(f'{environment}: linked {created}, failed {failed}')
