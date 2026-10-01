import secrets

from django.db import migrations, models

TICKET_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'


def backfill_ticket_codes(apps, schema_editor):
    Guest = apps.get_model('guests', 'Guest')
    used = set(Guest.objects.exclude(ticket_code=None).values_list('ticket_code', flat=True))
    for guest in Guest.objects.filter(ticket_code=None).only('pk').iterator():
        code = ''.join(secrets.choice(TICKET_ALPHABET) for _ in range(6))
        while code in used:
            code = ''.join(secrets.choice(TICKET_ALPHABET) for _ in range(6))
        used.add(code)
        Guest.objects.filter(pk=guest.pk).update(ticket_code=code)


class Migration(migrations.Migration):

    dependencies = [
        ('guests', '0014_deskuploadlink'),
    ]

    operations = [
        migrations.AddField(
            model_name='guest',
            name='ticket_code',
            field=models.CharField(editable=False, max_length=12, null=True),
        ),
        migrations.RunPython(backfill_ticket_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='guest',
            name='ticket_code',
            field=models.CharField(editable=False, max_length=12, unique=True),
        ),
    ]
