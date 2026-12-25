"""Search filters shared by the public search endpoints and saved-search alerts."""

from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date

SORTS = {
    'price': 'daily_rate', '-price': '-daily_rate', 'year': 'year', '-year': '-year', 'newest': '-created_at',
}


def _decimal(value):
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def search_vehicles(queryset, p):
    """Public rental search filters (also used by saved-search alerts). `p` is a dict-like of strings."""
    city = ' '.join(p.get('city', '').split())
    if city:
        queryset = queryset.filter(city__iexact=city)
    for key in ('country', 'state', 'era', 'transmission', 'drive_mode', 'make'):
        value = p.get(key, '').strip()
        if value:
            queryset = queryset.filter(**{f'{key}__iexact': value})
    q = p.get('q', '').strip()
    if q:
        queryset = queryset.filter(
            Q(make__icontains=q) | Q(model__icontains=q) | Q(name__icontains=q) | Q(city__icontains=q)
        )
    if _int(p.get('year_min')):
        queryset = queryset.filter(year__gte=_int(p.get('year_min')))
    if _int(p.get('year_max')):
        queryset = queryset.filter(year__lte=_int(p.get('year_max')))
    if _decimal(p.get('price_min')) is not None:
        queryset = queryset.filter(daily_rate__gte=_decimal(p.get('price_min')))
    if _decimal(p.get('price_max')) is not None:
        queryset = queryset.filter(daily_rate__lte=_decimal(p.get('price_max')))
    if p.get('instant_book') in ('1', 'true'):
        queryset = queryset.filter(instant_book=True)

    start = parse_date((p.get('start_date') or '').strip())
    end = parse_date((p.get('end_date') or '').strip())
    if start and end and start <= end:
        start_dt = timezone.make_aware(datetime.combine(start, time.min))
        end_dt = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
        from bookings.models import BlockedDate, Booking

        busy = Booking.objects.filter(
            status__in=Booking.HOLDING_STATUSES, start_at__lt=end_dt, end_at__gt=start_dt
        ).values('vehicle_id')
        blocked = BlockedDate.objects.filter(start_date__lte=end, end_date__gte=start).values('vehicle_id')
        queryset = queryset.exclude(pk__in=busy).exclude(pk__in=blocked)
    return queryset.order_by(SORTS.get(p.get('sort', ''), '-created_at'), '-id').distinct()



MAX_RADIUS_KM = 500
DEFAULT_RADIUS_KM = 50


def apply_distance(queryset, p):
    """Distance search: `lat`+`lng` or `near` (city, with optional `country`), within `radius_km`.

    Nearest first, each car annotated with `distance_km`. Cars without coordinates are left out
    of a distance search only. Raises a 400 for an unknown place or bad numbers."""
    import math

    from django.db.models import F, FloatField, Value
    from django.db.models.functions import ACos, Cast, Cos, Greatest, Least, Radians, Sin
    from rest_framework.exceptions import ValidationError

    from vrcrides.geocoding import geocode, valid_coordinates

    lat, lng, near = p.get('lat'), p.get('lng'), ' '.join((p.get('near') or '').split())
    if not near and lat in (None, '') and lng in (None, ''):
        return queryset
    if near:
        found = geocode(country=(p.get('country') or 'US').upper(), city=near)
        if not found:
            raise ValidationError({'near': ['We could not find that place. Try a nearby city.']})
        lat, lng = found
    elif not valid_coordinates(lat, lng):
        raise ValidationError({'lat': ['Give a valid latitude and longitude.']})
    lat, lng = float(lat), float(lng)
    radius = _decimal(p.get('radius_km'))
    radius = float(radius) if radius is not None and radius > 0 else DEFAULT_RADIUS_KM
    radius = min(radius, MAX_RADIUS_KM)

    dlat = radius / 111.0
    dlng = radius / max(1.0, 111.0 * math.cos(math.radians(lat)))
    queryset = queryset.filter(
        approx_latitude__isnull=False, approx_latitude__gte=lat - dlat, approx_latitude__lte=lat + dlat,
        approx_longitude__gte=lng - dlng, approx_longitude__lte=lng + dlng,
    )
    car_lat = Radians(Cast(F('approx_latitude'), FloatField()))
    car_lng = Radians(Cast(F('approx_longitude'), FloatField()))
    here_lat = Radians(Value(lat, output_field=FloatField()))
    here_lng = Radians(Value(lng, output_field=FloatField()))
    cosine = Cos(here_lat) * Cos(car_lat) * Cos(car_lng - here_lng) + Sin(here_lat) * Sin(car_lat)
    distance = Value(6371.0, output_field=FloatField()) * ACos(
        Least(Greatest(cosine, Value(-1.0, output_field=FloatField())), Value(1.0, output_field=FloatField())))
    return (queryset.annotate(distance_km=distance).filter(distance_km__lte=radius)
            .order_by('distance_km', '-id'))
