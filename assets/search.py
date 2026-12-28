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


def vocabulary():
    """Makes, models and cities people may type, from every public car of both kinds."""
    from marketplace.models import SaleListing

    from .listing import publicly_listed
    from .models import Vehicle
    from .search_terms import KNOWN_MAKES, city_names

    words = set(KNOWN_MAKES) | city_names()
    for model in (publicly_listed(Vehicle.objects.all()),
                  SaleListing.objects.filter(status__in=['active', 'under_offer'])):
        for row in model.values_list('make', 'model', 'city').distinct():
            words.update(w for w in row if w)
    return words


def all_makes():
    from marketplace.models import SaleListing

    from .listing import publicly_listed
    from .models import Vehicle

    makes = set(publicly_listed(Vehicle.objects.all()).values_list('make', flat=True))
    makes |= set(SaleListing.objects.filter(status__in=['active', 'under_offer']).values_list('make', flat=True))
    return {m for m in makes if m}


def text_filter(queryset, q, fields):
    """Every typed term (nicknames and typos fixed) must match one of the fields."""
    from .search_terms import understand

    for term in understand(q, vocabulary()):
        match = Q()
        for field in fields:
            match |= Q(**{f'{field}__icontains': term})
        queryset = queryset.filter(match)
    return queryset


def make_filter(queryset, value):
    from .search_terms import make_name

    value = ' '.join((value or '').split())
    return queryset.filter(make__iexact=make_name(value, all_makes())) if value else queryset


def search_vehicles(queryset, p):
    """Public rental search filters (also used by saved-search alerts). `p` is a dict-like of strings."""
    city = ' '.join(p.get('city', '').split())
    if city:
        queryset = queryset.filter(city__iexact=city)
    for key in ('country', 'state', 'era', 'transmission', 'drive_mode'):
        value = p.get(key, '').strip()
        if value:
            queryset = queryset.filter(**{f'{key}__iexact': value})
    queryset = make_filter(queryset, p.get('make'))
    q = p.get('q', '').strip()
    if q:
        queryset = text_filter(queryset, q, ('make', 'model', 'name', 'city'))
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


def listed_cities():
    from marketplace.models import SaleListing

    from .listing import publicly_listed
    from .models import Vehicle

    rows = set(publicly_listed(Vehicle.objects.all()).values_list('city', 'country'))
    rows |= set(SaleListing.objects.filter(status__in=['active', 'under_offer']).values_list('city', 'country'))
    return [(c, k) for c, k in rows if c]


def listed_places():
    """{(city, state, country)} of every place that has public cars of either kind."""
    from marketplace.models import SaleListing

    from .listing import publicly_listed
    from .models import Vehicle

    rows = set(publicly_listed(Vehicle.objects.all()).values_list('city', 'state', 'country'))
    rows |= set(SaleListing.objects.filter(status__in=['active', 'under_offer']).values_list('city', 'state', 'country'))
    return [(c, s, k) for c, s, k in rows if c]


def locate_near(near, country=None):
    """The place a typed `near` means (see search_terms.resolve_where), or None when unknown."""
    from .search_terms import resolve_where

    return resolve_where(near, listed_places(), country)


def place_filter(queryset, place):
    """Cars in a state or province, for a place of kind "state"."""
    state_names = [place['state'], place.get('state_name') or place['state']]
    query = Q(state__iexact=state_names[0]) | Q(state__iexact=state_names[1])
    return queryset.filter(query, country__iexact=place['country'])


def resolve_near(near, country=None):
    """(city, country) for a typed place, the country taken from the place when not given."""
    from .search_terms import resolve_place

    text = near if not country else f'{near.split(",")[0]}, {"Canada" if country.upper() == "CA" else "US"}'
    return resolve_place(text, listed_cities())
DEFAULT_RADIUS_KM = 50


def _distance_expression(lat: float, lng: float):
    from django.db.models import F, FloatField, Value
    from django.db.models.functions import ACos, Cast, Cos, Greatest, Least, Radians, Sin

    car_lat = Radians(Cast(F('approx_latitude'), FloatField()))
    car_lng = Radians(Cast(F('approx_longitude'), FloatField()))
    here_lat = Radians(Value(lat, output_field=FloatField()))
    here_lng = Radians(Value(lng, output_field=FloatField()))
    cosine = Cos(here_lat) * Cos(car_lat) * Cos(car_lng - here_lng) + Sin(here_lat) * Sin(car_lat)
    return Value(6371.0, output_field=FloatField()) * ACos(
        Least(Greatest(cosine, Value(-1.0, output_field=FloatField())), Value(1.0, output_field=FloatField())))


def is_person_position(p) -> bool:
    """`lat`/`lng` without `radius_km` (and without `near`) is the person's own position: every car gets a distance
    and none is filtered out. With `radius_km` it is a distance search, as before."""
    return (p.get('lat') not in (None, '') and p.get('lng') not in (None, '') and not p.get('near')
            and p.get('radius_km') in (None, ''))


def person_position(p):
    """The person's own position (`lat`/`lng` without a radius, or `from_lat`/`from_lng`), 2 decimals, or None."""
    from vrcrides.geocoding import valid_coordinates

    if is_person_position(p):
        lat, lng = p.get('lat'), p.get('lng')
    elif p.get('from_near'):  # the person's remembered place (ZIP, postal code or town), distances only
        place = locate_near(' '.join(str(p['from_near']).split()), p.get('country'))
        if not place or place.get('kind') == 'state':
            return None
        lat, lng = place['point']
    else:
        lat, lng = p.get('from_lat'), p.get('from_lng')
    if lat in (None, '') or lng in (None, '') or not valid_coordinates(lat, lng):
        return None
    return round(float(lat), 2), round(float(lng), 2)


def person_country(p) -> str | None:
    """Where the person is, 'US' or 'CA', for the distance unit (miles in the US, km in Canada): the country of
    the place they gave (`from_near` or `near`), else of their position, else None (the car's country is used)."""
    from vrcrides.places import country_at

    for key in ('from_near', 'near'):
        if p.get(key):
            place = locate_near(' '.join(str(p[key]).split()), p.get('country'))
            if place and place.get('country'):
                return str(place['country']).upper()
    here = person_position(p)
    if here is None and p.get('lat') not in (None, '') and p.get('lng') not in (None, ''):
        try:
            here = (float(p['lat']), float(p['lng']))
        except (TypeError, ValueError):
            here = None
    return country_at(*here) if here else None


def annotate_from_person(queryset, p):
    """Distance from the person (`from_lat`/`from_lng`) on every car, without filtering any out ("12 miles from
    you"). `sort=nearest` puts the nearest first and cars without a position last. A distance search
    (`near`/`lat`/`lng`) already annotated `distance_km` and is left as it is."""
    from django.db.models import F

    here = person_position(p)
    if here is None or p.get('near') or (p.get('lat') not in (None, '') and not is_person_position(p)):
        return queryset
    queryset = queryset.annotate(distance_km=_distance_expression(*here))
    if 'nearest' in (p.get('sort'), p.get('ordering')):
        queryset = queryset.order_by(F('distance_km').asc(nulls_last=True), '-id')
    return queryset


def apply_distance(queryset, p):
    """Distance search: `lat`+`lng` or `near` (city, with optional `country`), within `radius_km`.

    Nearest first, each car annotated with `distance_km`. Cars without coordinates are left out
    of a distance search only. Raises a 400 for an unknown place or bad numbers."""
    import math

    from django.db.models import F, FloatField, Value
    from django.db.models.functions import (
        ACos,
        Cast,
        Cos,
        Greatest,
        Least,
        Radians,
        Sin,
    )
    from rest_framework.exceptions import ValidationError

    from vrcrides.geocoding import geocode, valid_coordinates

    lat, lng, near = p.get('lat'), p.get('lng'), ' '.join((p.get('near') or '').split())
    if not near and lat in (None, '') and lng in (None, ''):
        return queryset
    if is_person_position(p):  # the person's position: distances only (annotate_from_person)
        if not valid_coordinates(lat, lng):
            raise ValidationError({'lat': ['Give a valid latitude and longitude.']})
        return queryset
    if near:
        place = locate_near(near, p.get('country'))
        if not place:
            raise ValidationError({'near': ['We could not find that place. Try a nearby city.']})
        if place['kind'] == 'state':
            return place_filter(queryset, place).order_by('-id')
        lat, lng = place['point']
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
