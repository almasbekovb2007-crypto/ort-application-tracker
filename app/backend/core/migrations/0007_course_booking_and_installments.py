from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('core', '0006_social_accounts')]
    operations = [
        migrations.RemoveConstraint(model_name='cohort', name='cohort_fee_range'),
        migrations.AddField(
            model_name='cohort', name='booking_fee_mode',
            field=models.CharField(choices=[('fixed', 'Фиксированная сумма'), ('percent', 'Процент')], default='fixed', max_length=10),
        ),
        migrations.AddField(
            model_name='application', name='booking_fee_snapshot',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=12),
        ),
        migrations.AddField(
            model_name='payment', name='purpose',
            field=models.CharField(choices=[('booking', 'Бронь'), ('balance', 'Остаток курса')], default='balance', max_length=10),
        ),
        migrations.AddField(
            model_name='payment', name='method',
            field=models.CharField(choices=[('online', 'Онлайн'), ('cash', 'Наличные')], default='online', max_length=10),
        ),
        migrations.AddField(
            model_name='payment', name='recorded_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='recorded_course_payments', to='core.user'),
        ),
        migrations.AddField(
            model_name='payment', name='paid_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='payment', name='application',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='payments', to='core.application'),
        ),
        migrations.AddConstraint(
            model_name='cohort',
            constraint=models.CheckConstraint(condition=models.Q(('booking_fee__gte', 0)) & (models.Q(('booking_fee_mode', 'fixed'), ('booking_fee__lte', models.F('price'))) | models.Q(('booking_fee_mode', 'percent'), ('booking_fee__lte', 100))), name='cohort_fee_range'),
        ),
    ]
