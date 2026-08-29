from django.db import migrations


def backfill_assignments(apps, schema_editor):
    StaffProfile = apps.get_model('accounts', 'StaffProfile')
    StaffPropertyAssignment = apps.get_model('attendance', 'StaffPropertyAssignment')

    for profile in StaffProfile.objects.filter(attendance_enabled=True, property__isnull=False):
        StaffPropertyAssignment.objects.get_or_create(
            staff=profile, property=profile.property, defaults={'is_active': True},
        )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0002_leaverequest'),
        ('accounts', '0007_staffprofile_attendance_enabled'),
    ]

    operations = [
        migrations.RunPython(backfill_assignments, noop),
    ]
