"""Filters for the public "Buy" search (also used by saved-search alerts)."""

from assets.search import _decimal, _int, make_filter, text_filter

from vrcrides.demo import hide_demo

from .models import SaleListing

SORTS = {'price': 'asking_price', '-price': '-asking_price', 'year': 'year', '-year': '-year',
         'newest': '-published_at'}


def public_listings(queryset=None):
    queryset = queryset if queryset is not None else SaleListing.objects.all()
    return hide_demo(queryset).filter(status__in=[SaleListing.Status.ACTIVE, SaleListing.Status.UNDER_OFFER],
                                      hidden_at__isnull=True, organization__owner__suspended_at__isnull=True)


def search_listings(queryset, p):
    for key in ('country', 'state', 'era', 'transmission', 'title_status'):
        value = (p.get(key) or '').strip()
        if value:
            queryset = queryset.filter(**{f'{key}__iexact': value})
    queryset = make_filter(queryset, p.get('make'))
    city = ' '.join((p.get('city') or '').split())
    if city:
        queryset = queryset.filter(city__iexact=city)
    q = (p.get('q') or '').strip()
    if q:
        queryset = text_filter(queryset, q, ('make', 'model', 'title', 'city'))
    if _int(p.get('year_min')):
        queryset = queryset.filter(year__gte=_int(p.get('year_min')))
    if _int(p.get('year_max')):
        queryset = queryset.filter(year__lte=_int(p.get('year_max')))
    if _decimal(p.get('price_min')) is not None:
        queryset = queryset.filter(asking_price__gte=_decimal(p.get('price_min')))
    if _decimal(p.get('price_max')) is not None:
        queryset = queryset.filter(asking_price__lte=_decimal(p.get('price_max')))
    if p.get('status') == 'active':
        queryset = queryset.filter(status=SaleListing.Status.ACTIVE)
    return queryset.order_by(SORTS.get(p.get('sort', ''), '-published_at'), '-id')


def listing_point(listing):
    """Approximate (lat, lng) of a listing: its car's, else its city centre; None if unknown."""
    from vrcrides.geocoding import _table

    car = listing.vehicle
    if car is not None and car.approx_latitude is not None:
        return float(car.approx_latitude), float(car.approx_longitude)
    found = _table(listing.country, listing.city, listing.state)
    return (float(found[0]), float(found[1])) if found else None


def listing_distances(queryset, lat, lng):
    """{listing id: km} for listings we can place."""
    from vrcrides.geocoding import haversine_km

    out = {}
    for listing in queryset.select_related('vehicle'):
        point = listing_point(listing)
        if point:
            out[listing.pk] = haversine_km(lat, lng, *point)
    return out


def apply_listing_distance(queryset, p):
    """Buy search around a place (`near`, optional `country`, `radius_km`), nearest first, with distance_km."""
    from django.db.models import Case, FloatField, Value, When
    from rest_framework.exceptions import ValidationError

    from assets.search import DEFAULT_RADIUS_KM, MAX_RADIUS_KM, locate_near, place_filter

    near = ' '.join((p.get('near') or '').split())
    if not near:
        return queryset
    place = locate_near(near, p.get('country'))
    if not place:
        raise ValidationError({'near': ['We could not find that place. Try a nearby city.']})
    if place['kind'] == 'state':
        return place_filter(queryset, place).order_by('-published_at', '-id')
    found = place['point']
    radius = _decimal(p.get('radius_km'))
    radius = min(float(radius) if radius is not None and radius > 0 else DEFAULT_RADIUS_KM, MAX_RADIUS_KM)
    near_ids = {pk: km for pk, km in listing_distances(queryset, *map(float, found)).items() if km <= radius}
    if not near_ids:
        return queryset.none()
    return (queryset.filter(pk__in=near_ids)
            .annotate(distance_km=Case(*[When(pk=pk, then=Value(km)) for pk, km in near_ids.items()],
                                       output_field=FloatField()))
            .order_by('distance_km', '-id'))
