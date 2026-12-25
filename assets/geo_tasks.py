"""Keep each car's approximate coordinates in step with its city / state / postal code."""

from vrcrides.geocoding import geocode

from .models import Vehicle


def location_key(vehicle) -> str:
    parts = (vehicle.country, vehicle.state, vehicle.city, vehicle.postal_code)
    return '|'.join(' '.join(str(p or '').lower().split()) for p in parts)


def locate_vehicle(vehicle_id, *, force: bool = False) -> bool:
    """Set approx_latitude/longitude (or clear them) when the location changed. True if located."""
    vehicle = Vehicle.objects.filter(pk=vehicle_id).first()
    if vehicle is None:
        return False
    key = location_key(vehicle)
    if not force and key == vehicle.location_key and vehicle.approx_latitude is not None:
        return True
    found = geocode(country=vehicle.country, state=vehicle.state, city=vehicle.city,
                    postal_code=vehicle.postal_code)
    lat, lng = found if found else (None, None)
    Vehicle.objects.filter(pk=vehicle.pk).update(approx_latitude=lat, approx_longitude=lng, location_key=key)
    return found is not None
