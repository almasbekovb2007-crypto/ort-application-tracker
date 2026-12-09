from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [('core', '0003_teacher_profiles_and_cohort_teachers')]
    operations = [
        migrations.AddField(model_name='user', name='email_verified', field=models.BooleanField(default=False)),
        migrations.RunSQL('UPDATE users SET email_verified = TRUE', migrations.RunSQL.noop),
        migrations.CreateModel(
            name='EmailCode',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(db_index=True, max_length=254)),
                ('purpose', models.CharField(choices=[('verify', 'Подтверждение почты'), ('reset', 'Сброс пароля')], max_length=10)),
                ('code_hash', models.CharField(max_length=128)),
                ('payload', models.JSONField(default=dict)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={'db_table': 'email_codes', 'indexes': [models.Index(fields=['email', 'purpose', 'created_at'], name='email_codes_email_57f6c0_idx')]},
        ),
    ]
