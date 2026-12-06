from django.db import migrations


SQL = '''
ALTER TABLE courses ADD CONSTRAINT bagyt_course_center_pair UNIQUE (id, center_id);
ALTER TABLE teachers ADD CONSTRAINT bagyt_teacher_center_pair UNIQUE (id, center_id);
ALTER TABLE cohorts ADD CONSTRAINT bagyt_cohort_course_center_fk
  FOREIGN KEY (course_id, center_id) REFERENCES courses(id, center_id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE cohorts ADD CONSTRAINT bagyt_cohort_teacher_center_fk
  FOREIGN KEY (teacher_id, center_id) REFERENCES teachers(id, center_id) DEFERRABLE INITIALLY DEFERRED;
'''


def forward(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql': schema_editor.execute(SQL)


def backward(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute('ALTER TABLE cohorts DROP CONSTRAINT bagyt_cohort_teacher_center_fk; ALTER TABLE cohorts DROP CONSTRAINT bagyt_cohort_course_center_fk; ALTER TABLE teachers DROP CONSTRAINT bagyt_teacher_center_pair; ALTER TABLE courses DROP CONSTRAINT bagyt_course_center_pair;')


class Migration(migrations.Migration):
    dependencies = [('core', '0001_initial')]
    operations = [migrations.RunPython(forward, backward)]
