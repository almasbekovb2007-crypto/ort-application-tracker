from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('core', '0008_favorites')]

    operations = [
        migrations.AlterField(
            model_name='payment', name='application',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='payments', to='core.application'),
        ),
        migrations.AddField(
            model_name='payment', name='trial_registration',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='payments', to='core.trialregistration'),
        ),
        migrations.AlterField(
            model_name='payment', name='purpose',
            field=models.CharField(choices=[('booking', 'Бронь'), ('balance', 'Остаток курса'), ('trial', 'Пробный тест')], default='balance', max_length=10),
        ),
        migrations.AlterField(
            model_name='trialregistration', name='status',
            field=models.CharField(choices=[('pending_payment', 'Ожидает оплаты'), ('registered', 'Записан'), ('cancelled', 'Отменена'), ('attended', 'Посетил')], default='registered', max_length=20),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.CheckConstraint(condition=(models.Q(('application__isnull', False), ('trial_registration__isnull', True)) | models.Q(('application__isnull', True), ('trial_registration__isnull', False))), name='payment_has_one_target'),
        ),
    ]
