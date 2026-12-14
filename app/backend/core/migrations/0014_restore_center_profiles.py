from django.db import migrations


def restore_center_profiles(apps, schema_editor):
    alias = schema_editor.connection.alias
    User = apps.get_model('core', 'User')
    City = apps.get_model('core', 'City')
    Center = apps.get_model('core', 'Center')

    owners = User.objects.using(alias).filter(role__name='center', owned_center__isnull=True)
    if not owners.exists():
        return

    default_city, _ = City.objects.using(alias).get_or_create(name='Бишкек')
    for owner in owners.iterator():
        name = owner.full_name.strip() or 'Учебный центр'
        Center.objects.using(alias).get_or_create(owner_id=owner.pk, defaults={
            'city_id': owner.city_id or default_city.pk,
            'name': name,
            'phone': owner.phone,
            'address': '',
            'mark': name[0],
            'verification_status': 'pending',
        })


class Migration(migrations.Migration):
    dependencies = [('core', '0013_center_trial_results')]
    operations = [migrations.RunPython(restore_center_profiles, migrations.RunPython.noop)]
