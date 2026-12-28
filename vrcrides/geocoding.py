"""Approximate coordinates for cars and places (map and distance search).

Only the city, state/province and postal code are ever sent to a provider, never the
street address, and results are rounded to 2 decimals (about 1 km) before they are
stored or shown. The exact address stays private until a booking is confirmed.

Provider: GEOCODING_PROVIDER=mapbox with GEOCODING_API_KEY. With no key (or when the
provider fails) a built-in table of city centres and an offline list of US and Canadian towns,
ZIP and postal areas (GeoNames, see places.py) are used; places in neither get no coordinates
and simply do not appear in distance searches or on the map.
"""

import json
import logging
import math
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)

TWO_PLACES = Decimal('0.01')

# (country, city lower-case) -> (lat, lng) of the city centre.
CITY_CENTRES = {
    ('US', 'atlanta'): (33.749, -84.388), ('US', 'austin'): (30.267, -97.743),
    ('US', 'baltimore'): (39.290, -76.612), ('US', 'boise'): (43.615, -116.202),
    ('US', 'boston'): (42.360, -71.059), ('US', 'charlotte'): (35.227, -80.843),
    ('US', 'chicago'): (41.878, -87.630), ('US', 'cleveland'): (41.499, -81.694),
    ('US', 'columbus'): (39.961, -82.999), ('US', 'dallas'): (32.777, -96.797),
    ('US', 'denver'): (39.739, -104.990), ('US', 'detroit'): (42.331, -83.046),
    ('US', 'honolulu'): (21.307, -157.858), ('US', 'houston'): (29.760, -95.370),
    ('US', 'indianapolis'): (39.768, -86.158), ('US', 'kansas city'): (39.100, -94.579),
    ('US', 'las vegas'): (36.170, -115.140), ('US', 'los angeles'): (34.052, -118.244),
    ('US', 'miami'): (25.762, -80.192), ('US', 'milwaukee'): (43.039, -87.906),
    ('US', 'minneapolis'): (44.978, -93.265), ('US', 'nashville'): (36.163, -86.781),
    ('US', 'new orleans'): (29.951, -90.072), ('US', 'new york'): (40.713, -74.006),
    ('US', 'orlando'): (28.538, -81.379), ('US', 'philadelphia'): (39.953, -75.165),
    ('US', 'palm springs'): (33.830, -116.545), ('US', 'phoenix'): (33.448, -112.074), ('US', 'pittsburgh'): (40.441, -79.996),
    ('US', 'portland'): (45.515, -122.679), ('US', 'raleigh'): (35.780, -78.639),
    ('US', 'sacramento'): (38.582, -121.494), ('US', 'salt lake city'): (40.761, -111.891),
    ('US', 'san antonio'): (29.424, -98.494), ('US', 'san diego'): (32.716, -117.161),
    ('US', 'san francisco'): (37.775, -122.419), ('US', 'san jose'): (37.338, -121.886),
    ('US', 'scottsdale'): (33.494, -111.926), ('US', 'seattle'): (47.606, -122.332),
    ('US', 'st. louis'): (38.627, -90.199), ('US', 'tampa'): (27.951, -82.457),
    ('US', 'tucson'): (32.222, -110.975), ('US', 'washington'): (38.907, -77.037),
    ('CA', 'calgary'): (51.045, -114.072), ('CA', 'edmonton'): (53.546, -113.494),
    ('CA', 'halifax'): (44.649, -63.575), ('CA', 'hamilton'): (43.256, -79.869),
    ('CA', 'kelowna'): (49.888, -119.496), ('CA', 'london'): (42.984, -81.245),
    ('CA', 'montreal'): (45.502, -73.567), ('CA', 'ottawa'): (45.421, -75.697),
    ('CA', 'quebec city'): (46.814, -71.208), ('CA', 'regina'): (50.445, -104.619),
    ('CA', 'saskatoon'): (52.157, -106.670), ('CA', 'toronto'): (43.653, -79.383),
    ('CA', 'vancouver'): (49.283, -123.121), ('CA', 'victoria'): (48.428, -123.366),
    ('CA', 'winnipeg'): (49.895, -97.138),
}


def approximate(lat, lng) -> tuple[Decimal, Decimal]:
    return (Decimal(str(lat)).quantize(TWO_PLACES, ROUND_HALF_UP),
            Decimal(str(lng)).quantize(TWO_PLACES, ROUND_HALF_UP))


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (float(lat1), float(lng1), float(lat2), float(lng2)))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def provider() -> str:
    if (getattr(settings, 'GEOCODING_PROVIDER', '') or '').lower() == 'mapbox' and getattr(
            settings, 'GEOCODING_API_KEY', ''):
        return 'mapbox'
    return 'none'


# A ZIP or postal area is used only when it lies near the town given (a typo'd or out-of-town code must not move
# the car to another state).
POSTAL_TOWN_MAX_KM = 60


def _table(country: str, city: str, state: str = '', postal_code: str = ''):
    lat_lng_precision = _table_with_precision(country, city, state, postal_code)
    return lat_lng_precision[:2] if lat_lng_precision else None


def _table_with_precision(country: str, city: str, state: str = '', postal_code: str = ''):
    """Offline lookup, most precise first: the ZIP or postal area (when it lies near the town), the town named with
    its state, the city table, the postal code alone, then the biggest town of that name.
    Returns (lat, lng, precision) with precision 'postal' or 'town', or None."""
    from . import places

    country = (country or 'US').upper()
    name = ' '.join((city or '').split())
    code = places.state_code(state, country) if state else ''
    towns = places.towns_named(name, code or None, country) if name else []
    postal = places.postal_for(postal_code)
    if postal is not None and postal.country != country:
        postal = None
    town = None
    if towns and code:
        town = (towns[0].lat, towns[0].lng)
    elif CITY_CENTRES.get((country, name.lower())):
        town = CITY_CENTRES[(country, name.lower())]
    elif towns:
        town = (towns[0].lat, towns[0].lng)
    if postal is not None and (town is None or haversine_km(postal.lat, postal.lng, *town) <= POSTAL_TOWN_MAX_KM):
        return (*approximate(postal.lat, postal.lng), 'postal')
    if town is not None:
        return (*approximate(*town), 'town')
    return None


def geocode_with_precision(*, country: str, state: str = '', city: str = '', postal_code: str = ''):
    """Like geocode(), with where the position came from ('postal' or 'town')."""
    if provider() == 'mapbox':
        try:
            found = _mapbox(country, state, city, postal_code)
            if found:
                return (*found, 'postal' if postal_code else 'town')
        except Exception:  # noqa: BLE001
            logger.warning('Geocoding provider failed; using the offline place list')
    return _table_with_precision(country, city, state, postal_code)


CENSUS_URL = 'https://geocoding.geo.census.gov/geocoder/locations/onelineaddress'


def geocode_exact_us(address: str):
    """A street address the owner chose to make public (business location), through the US Census Bureau's free
    geocoder (public domain, no key). (lat, lng) to 5 decimals, or None. Never raises. US only."""
    if not address:
        return None
    try:
        url = CENSUS_URL + '?' + urlencode({'address': address, 'benchmark': 'Public_AR_Current', 'format': 'json'})
        with urlopen(Request(url, headers={'User-Agent': 'vrcrides-geocoder'}), timeout=8) as r:
            matches = json.load(r)['result']['addressMatches']
        if not matches:
            return None
        c = matches[0]['coordinates']
        q = Decimal('0.00001')
        return Decimal(str(c['y'])).quantize(q), Decimal(str(c['x'])).quantize(q)
    except Exception:  # noqa: BLE001 - service down: no exact position, the area circle stays
        logger.warning('Exact address geocoding failed')
        return None


def _mapbox(country: str, state: str, city: str, postal_code: str):
    query = ', '.join(part for part in (postal_code, city, state) if part)
    if not query:
        return None
    params = urlencode({'country': (country or 'US').lower(), 'types': 'postcode,place,locality',
                        'limit': 1, 'access_token': settings.GEOCODING_API_KEY})
    url = f'https://api.mapbox.com/search/geocode/v6/forward?q={quote(query)}&{params}'
    with urlopen(Request(url, headers={'User-Agent': 'vrc-rides-api'}), timeout=4) as response:  # noqa: S310
        payload = json.loads(response.read())
    features = payload.get('features') or []
    if not features:
        return None
    lng, lat = features[0]['geometry']['coordinates'][:2]
    return approximate(lat, lng)


def geocode(*, country: str, state: str = '', city: str = '', postal_code: str = ''):
    """Approximate (lat, lng) as 2-decimal Decimals, or None. Never raises."""
    if provider() == 'mapbox':
        try:
            found = _mapbox(country, state, city, postal_code)
            if found:
                return found
        except Exception:  # noqa: BLE001 - provider down or quota: fall back to the table
            logger.warning('Geocoding provider failed; using the offline place list')
    return _table(country, city, state, postal_code)


def valid_coordinates(lat, lng) -> bool:
    try:
        return -90 <= float(lat) <= 90 and -180 <= float(lng) <= 180
    except (TypeError, ValueError):
        return False


SIMILAR_NEAR_KM = 160


def order_similar(source_point, source_era, candidates, limit=4):
    """Similar cars: those near the source car first (nearest first), then same-era cars, then the rest.

    `candidates` is [(item, (lat, lng) or None, era)]. Returns [(item, km or None)] with at most `limit`."""
    scored = []
    for item, point, era in candidates:
        km = haversine_km(*source_point, *point) if source_point and point else None
        near = km is not None and km <= SIMILAR_NEAR_KM
        group = 0 if near else (1 if era and era == source_era else 2)
        scored.append((group, km if near else (km if km is not None else float('inf')), item, km))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [(item, km) for _, _, item, km in scored[:limit]]
