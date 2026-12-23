"""
Backfill new vehicle fields on existing rows without changing what owners entered:
country stays US (the old default), currency follows the country, time zone comes
from the state, and era is copied from the legacy category when it is one of the
known eras. Existing cars have no daily rate, so the listing gate keeps them
unlisted until the owner sets one.
"""

from django.db import migrations

from vrcrides.geo import currency_for_country, default_timezone_for

ERAS = {'vintage', 'classic', 'retro', 'modern'}


def forwards(apps, schema_editor):
    Vehicle = apps.get_model('assets', 'Vehicle')
    for vehicle in Vehicle.objects.all().iterator():
        vehicle.currency = currency_for_country(vehicle.country)
        if not vehicle.timezone:
            vehicle.timezone = default_timezone_for(vehicle.country, vehicle.state)
        category = (vehicle.category or '').strip().lower()
        if not vehicle.era and category in ERAS:
            vehicle.era = category
        vehicle.save(update_fields=['currency', 'timezone', 'era'])


class Migration(migrations.Migration):
    dependencies = [
        ('assets', '0005_package_vehicle_vehicle_address_line_and_more'),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
