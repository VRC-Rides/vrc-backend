"""Keep each car's approximate coordinates in step with its city / state / postal code."""

from vrcrides.geocoding import geocode_exact_us, geocode_with_precision

from .models import Vehicle


def location_key(vehicle) -> str:
    parts = (vehicle.country, vehicle.state, vehicle.city, vehicle.postal_code)
    if vehicle.show_exact_address:  # the exact position follows the street address only when it is shown
        parts += ('exact', vehicle.address_line)
    return '|'.join(' '.join(str(p or '').lower().split()) for p in parts)


def locate_vehicle(vehicle_id, *, force: bool = False) -> bool:
    """Set the approximate position (ZIP or postal area, else town centre) and, when the owner chose to show a
    business address, its exact position. True if located."""
    vehicle = Vehicle.objects.filter(pk=vehicle_id).first()
    if vehicle is None:
        return False
    key = location_key(vehicle)
    if not force and key == vehicle.location_key and vehicle.approx_latitude is not None:
        return True
    found = geocode_with_precision(country=vehicle.country, state=vehicle.state, city=vehicle.city,
                                   postal_code=vehicle.postal_code)
    lat, lng, precision = found if found else (None, None, '')
    exact = None
    if vehicle.show_exact_address and vehicle.country == 'US' and vehicle.address_line:
        exact = geocode_exact_us(', '.join(p for p in (vehicle.address_line, vehicle.city, vehicle.state,
                                                       vehicle.postal_code) if p))
    Vehicle.objects.filter(pk=vehicle.pk).update(
        approx_latitude=lat, approx_longitude=lng, location_key=key, location_precision=precision,
        exact_latitude=exact[0] if exact else None, exact_longitude=exact[1] if exact else None)
    return found is not None
