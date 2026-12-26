"""One call that tells a search page everything around its results: how many cars match, the
cities and makes to choose from (with counts), the place understood and its distance unit, and,
when nothing matches, a way forward (nearest cars, the other kind of listing, a filter to drop)."""

from collections import Counter

from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from marketplace.models import SaleListing
from marketplace.search import (
    apply_listing_distance,
    listing_distances,
    public_listings,
    search_listings,
)
from marketplace.serializers import SaleListingSerializer
from vrcrides.geo import ERAS, era_for_year
from vrcrides.geocoding import geocode, haversine_km

from .listing import publicly_listed
from .models import Vehicle
from .search import apply_distance, resolve_near, search_vehicles, vocabulary
from .search_terms import make_name, proper_make, understand
from .serializers import VehiclePublicSerializer

PLACE_KEYS = ('near', 'radius_km', 'lat', 'lng', 'city')

# Filters a person can drop, in the order we suggest them; each is one or more query keys.
DROPPABLE = {
    'rent': [('dates', ('start_date', 'end_date')), ('instant_book', ('instant_book',)),
             ('price', ('price_min', 'price_max')), ('year', ('year_min', 'year_max')),
             ('transmission', ('transmission',)), ('era', ('era',)), ('make', ('make',)), ('q', ('q',)),
             ('where', PLACE_KEYS)],
    'buy': [('price', ('price_min', 'price_max')), ('year', ('year_min', 'year_max')),
            ('transmission', ('transmission',)), ('era', ('era',)), ('make', ('make',)), ('q', ('q',)),
            ('where', PLACE_KEYS)],
}

# What carries over when we look for the same car in the other kind of listing.
SHARED_KEYS = ('q', 'make', 'near', 'country', 'radius_km', 'year_min', 'year_max', 'era', 'transmission')

NEAREST_LIMIT = 6

# Steps that price choices are rounded to: per day for rentals, asking price for sales.
PRICE_STEPS = {'rent': (25, 50, 100), 'buy': (1000, 5000, 10000)}


def _price(row):
    value = getattr(row, 'asking_price', None) if hasattr(row, 'asking_price') else getattr(row, 'daily_rate', None)
    return float(value) if value is not None else None


def _round_price(value, mode):
    small, mid, big = PRICE_STEPS[mode]
    step = small if value < small * 10 else (mid if value < mid * 10 else big)
    return max(step, int(round(value / step)) * step)


def _money(value):
    return f'${value:,.0f}'


def price_choices(rows, mode):
    """Up to three bands (under, between, and up) split where the listed prices fall, each with
    the number of cars it shows. Bands follow the filter: price_min and price_max include the edge."""
    prices = sorted(p for p in (_price(r) for r in rows) if p is not None)
    if not prices:
        return []
    cuts = []
    for share in (1 / 3, 2 / 3):
        cut = _round_price(prices[min(len(prices) - 1, int(len(prices) * share))], mode)
        if prices[0] < cut <= prices[-1] and cut not in cuts:
            cuts.append(cut)
    if not cuts:
        return []

    def count(low, high):
        return sum(1 for p in prices if (low is None or p >= low) and (high is None or p <= high))

    bands = [(None, cuts[0], f'Under {_money(cuts[0])}')]
    if len(cuts) == 2:
        bands.append((cuts[0], cuts[1], f'{_money(cuts[0])} to {_money(cuts[1])}'))
    bands.append((cuts[-1], None, f'{_money(cuts[-1])} and up'))
    out = []
    for low, high, label in bands:
        n = count(low, high)
        if n:
            out.append({'label': label, 'price_min': str(low) if low else '', 'price_max': str(high) if high else '',
                        'count': n})
    return out


def year_choices(rows):
    decades = Counter(r.year // 10 * 10 for r in rows if r.year)
    return [{'label': f'{d}s', 'year_min': d, 'year_max': d + 9, 'count': n} for d, n in sorted(decades.items())]


def era_choices(rows):
    counts = Counter(era_for_year(r.year) for r in rows if r.year)
    return [{**era, 'count': counts[era['code']]} for era in ERAS if counts[era['code']]]


def transmission_choices(rows):
    counts = Counter((r.transmission or '').strip().lower() for r in rows)
    return [{'value': v, 'label': v.title(), 'count': counts[v]} for v in ('automatic', 'manual') if counts[v]]


def _params(query, drop=()):
    return {k: v for k, v in query.items() if v not in (None, '') and k not in drop}


def _results(mode, p):
    """The matching rows for a mode, or None when the place cannot be found."""
    try:
        if mode == 'buy':
            return list(apply_listing_distance(search_listings(public_listings(SaleListing.objects.all()), p), p))
        return list(apply_distance(search_vehicles(publicly_listed(Vehicle.objects.all()), p), p))
    except ValidationError:
        return None


class SearchSummaryView(APIView):
    permission_classes = (AllowAny,)
    authentication_classes = ()

    def get(self, request):
        query = {k: request.query_params.get(k) for k in request.query_params}
        mode = 'buy' if query.pop('mode', 'rent') == 'buy' else 'rent'
        p = _params(query)

        place = None
        if p.get('near'):
            found = resolve_near(p['near'], p.get('country'))
            place = {'city': found[0], 'country': found[1], 'unit': 'km' if found[1] == 'CA' else 'mi'} \
                if found else {'city': p['near'], 'country': None, 'unit': None, 'unknown': True}
        unit = (place or {}).get('unit') or ({'CA': 'km', 'US': 'mi'}.get((p.get('country') or '').upper()))

        rows = _results(mode, p) or []
        makes = Counter(r.make for r in (_results(mode, _params(p, ('make',))) or []) if r.make)
        cities = Counter((r.city, r.state, r.country) for r in (_results(mode, _params(p, PLACE_KEYS)) or []) if r.city)
        data = {
            'mode': mode,
            'total': len(rows),
            'place': place,
            'unit': unit,
            'terms': understand(p.get('q', ''), vocabulary()) if p.get('q') else [],
            'makes': [{'make': m, 'count': n} for m, n in sorted(makes.items(), key=lambda x: (-x[1], x[0]))],
            'cities': [{'city': c, 'state': s, 'country': k, 'count': n}
                       for (c, s, k), n in sorted(cities.items(), key=lambda x: (-x[1], x[0][0]))],
            'make_label': proper_make(make_name(p['make'], makes)) if p.get('make') else None,
            # Quick choices for the Era, Year, Price and Transmission filters, each counted with the
            # other filters applied but not its own.
            'facets': {
                'era': era_choices(_results(mode, _params(p, ('era',))) or []),
                'year': year_choices(_results(mode, _params(p, ('year_min', 'year_max'))) or []),
                'price': price_choices(_results(mode, _params(p, ('price_min', 'price_max'))) or [], mode),
                'transmission': transmission_choices(_results(mode, _params(p, ('transmission',))) or []),
            },
        }
        if not rows:
            data['help'] = self._help(mode, p, place, request)
        return Response(data)

    def _help(self, mode, p, place, request):
        out = {'nearest': [], 'other_mode': None, 'drop': []}
        if place and not place.get('unknown'):
            out['nearest'] = self._nearest(mode, p, place, request)
        other = 'buy' if mode == 'rent' else 'rent'
        shared = {k: v for k, v in p.items() if k in SHARED_KEYS}
        if shared.get('q') or shared.get('make'):
            count = len(_results(other, shared) or [])
            if count:
                out['other_mode'] = {'mode': other, 'count': count}
        for name, keys in DROPPABLE[mode]:
            if any(p.get(k) for k in keys):
                count = len(_results(mode, _params(p, keys)) or [])
                if count:
                    out['drop'].append({'filter': name, 'keys': list(keys), 'count': count})
        return out

    def _nearest(self, mode, p, place, request):
        centre = geocode(country=place['country'], city=place['city'])
        if not centre:
            return []
        lat, lng = map(float, centre)
        rows = _results(mode, _params(p, PLACE_KEYS)) or []
        if mode == 'buy':
            ids = {r.pk: r for r in rows}
            pairs = [(km, ids[pk]) for pk, km in listing_distances(
                SaleListing.objects.filter(pk__in=ids), lat, lng).items()]
            serializer = SaleListingSerializer
        else:
            pairs = [(haversine_km(lat, lng, r.approx_latitude, r.approx_longitude), r)
                     for r in rows if r.approx_latitude is not None]
            serializer = VehiclePublicSerializer
        pairs.sort(key=lambda x: x[0])
        picked = []
        for km, row in pairs[:NEAREST_LIMIT]:
            row.distance_km = km
            picked.append(row)
        return serializer(picked, many=True, context={'request': request}).data
