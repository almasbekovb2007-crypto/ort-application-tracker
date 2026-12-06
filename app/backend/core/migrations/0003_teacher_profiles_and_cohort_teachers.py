from django.db import migrations, models


def populate_existing(apps, schema_editor):
    Teacher = apps.get_model('core', 'Teacher')
    Cohort = apps.get_model('core', 'Cohort')
    for teacher in Teacher.objects.all().iterator():
        if teacher.specialization.strip():
            teacher.subjects = [teacher.specialization.strip()]
            teacher.save(update_fields=['subjects'])
    through = Cohort.teachers.through
    through.objects.bulk_create([through(cohort_id=cohort.id, teacher_id=cohort.teacher_id)
        for cohort in Cohort.objects.all().iterator()], ignore_conflicts=True)


class Migration(migrations.Migration):
    dependencies = [('core', '0002_center_integrity')]
    operations = [
        migrations.AddField(model_name='teacher', name='subjects', field=models.JSONField(default=list)),
        migrations.AddField(model_name='teacher', name='description', field=models.CharField(max_length=1000, blank=True)),
        migrations.AddField(model_name='course', name='is_comprehensive', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='cohort', name='teachers', field=models.ManyToManyField(related_name='teaching_cohorts', to='core.teacher')),
        migrations.RunPython(populate_existing, migrations.RunPython.noop),
    ]
