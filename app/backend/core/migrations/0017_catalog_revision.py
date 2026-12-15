from django.db import migrations, models


CATALOG_TABLES = (
    'courses', 'centers', 'cohorts', 'teachers', 'cohorts_teachers',
    'categories', 'languages', 'schedules', 'discounts',
)


def install_catalog_triggers(apps, schema_editor):
    apps.get_model('core', 'CatalogRevision').objects.using(schema_editor.connection.alias).create(pk=1)
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute('''
        CREATE FUNCTION bump_catalog_revision() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE core_catalogrevision SET version = version + 1 WHERE id = 1;
            RETURN NULL;
        END;
        $$
    ''')
    for table in CATALOG_TABLES:
        schema_editor.execute(f'''
            CREATE TRIGGER catalog_revision_changed
            AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION bump_catalog_revision()
        ''')


def remove_catalog_triggers(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for table in CATALOG_TABLES:
            schema_editor.execute(f'DROP TRIGGER catalog_revision_changed ON {table}')
        schema_editor.execute('DROP FUNCTION bump_catalog_revision()')


class Migration(migrations.Migration):
    dependencies = [('core', '0016_course_checkout_request')]
    operations = [
        migrations.CreateModel(
            name='CatalogRevision',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.PositiveBigIntegerField(default=0)),
            ],
        ),
        migrations.RunPython(install_catalog_triggers, remove_catalog_triggers),
    ]
