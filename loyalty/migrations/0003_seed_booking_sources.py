from django.db import migrations


def seed_sources(apps, schema_editor):
    # BookingSource.choices is static Python data (not a DB-backed field),
    # so importing the real enum here (rather than the historical model) is
    # the only way to read it — it can never appear on the historical model.
    from guests.models import GuestCheckinSession

    LoyaltyBookingSourceRule = apps.get_model('loyalty', 'LoyaltyBookingSourceRule')
    for choice, _label in GuestCheckinSession.BookingSource.choices:
        LoyaltyBookingSourceRule.objects.get_or_create(booking_source=choice, defaults={'enabled': True})


def unseed_sources(apps, schema_editor):
    LoyaltyBookingSourceRule = apps.get_model('loyalty', 'LoyaltyBookingSourceRule')
    LoyaltyBookingSourceRule.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('loyalty', '0002_loyaltybookingsourcerule_and_more'),
    ]

    operations = [
        migrations.RunPython(seed_sources, unseed_sources),
    ]
