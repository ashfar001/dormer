from django.db import migrations


def reassign_inventory_staff(apps, schema_editor):
    StaffProfile = apps.get_model('accounts', 'StaffProfile')
    StaffPreset = apps.get_model('accounts', 'StaffPreset')
    StaffProfile.objects.filter(role='inventory_staff').update(role='staff')
    StaffPreset.objects.filter(role='inventory_staff').update(role='staff')


def reverse_noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0005_alter_staffprofile_role_add_staff'),
    ]

    operations = [
        migrations.RunPython(reassign_inventory_staff, reverse_noop),
    ]
