"""Correct the time zones already saved (email approval round):
- every sale listing takes its zone from its own place (vrcrides/place_zones.py);
- a car whose zone is still its state's main zone moves to its town's zone where the state has two (a zone an owner
  chose by hand is kept);
- a booking saved with 'UTC' (a missing value) takes its car's zone."""

from django.db import migrations


def fix(apps, schema_editor):
    from vrcrides.geo import default_timezone_for
    from vrcrides.place_zones import timezone_for_place

    Vehicle = apps.get_model('assets', 'Vehicle')
    SaleListing = apps.get_model('marketplace', 'SaleListing')
    Booking = apps.get_model('bookings', 'Booking')

    for v in Vehicle.objects.all():
        place = timezone_for_place(v.country, v.state, v.city, v.approx_latitude, v.approx_longitude)
        if not v.timezone or (v.timezone == default_timezone_for(v.country, v.state) and v.timezone != place):
            Vehicle.objects.filter(pk=v.pk).update(timezone=place)
    for s in SaleListing.objects.select_related('vehicle'):
        lat = lng = None
        if s.vehicle_id and (s.vehicle.city or '').strip().lower() == (s.city or '').strip().lower():
            lat, lng = s.vehicle.approx_latitude, s.vehicle.approx_longitude
        SaleListing.objects.filter(pk=s.pk).update(timezone=timezone_for_place(s.country, s.state, s.city, lat, lng))
    for b in Booking.objects.filter(timezone__in=('', 'UTC')).select_related('vehicle'):
        if b.vehicle.timezone:
            Booking.objects.filter(pk=b.pk).update(timezone=b.vehicle.timezone)


class Migration(migrations.Migration):

    dependencies = [
        ('marketplace', '0006_salelisting_timezone'),
        ('assets', '0012_vehicle_hidden_at_vehicle_hidden_reason'),
        ('bookings', '0006_guest_booking_card_hold'),
    ]

    operations = [migrations.RunPython(fix, migrations.RunPython.noop)]
