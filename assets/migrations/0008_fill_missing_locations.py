from django.db import migrations


def fill_missing(apps, schema_editor):
    """Give cars with no coordinates an approximate position from the offline place list.

    Only rows with no coordinates are touched; existing coordinates are never changed."""
    from vrcrides.geocoding import _table

    Vehicle = apps.get_model('assets', 'Vehicle')
    for car in Vehicle.objects.filter(approx_latitude__isnull=True).exclude(city='').iterator():
        found = _table(car.country, car.city, car.state, car.postal_code)
        if not found:
            continue
        key = '|'.join(' '.join(str(p or '').lower().split())
                       for p in (car.country, car.state, car.city, car.postal_code))
        Vehicle.objects.filter(pk=car.pk, approx_latitude__isnull=True).update(
            approx_latitude=found[0], approx_longitude=found[1], location_key=key)


class Migration(migrations.Migration):
    dependencies = [('assets', '0007_vehicle_approx_location')]
    operations = [migrations.RunPython(fill_missing, migrations.RunPython.noop)]
