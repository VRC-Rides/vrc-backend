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
from vrcrides import places
from vrcrides.geocoding import haversine_km

from .listing import publicly_listed
from .models import Vehicle
from .search import apply_distance, locate_near, search_vehicles, vocabulary
from .search_terms import understand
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

        place, point = None, None
        if p.get('near'):
            found = locate_near(p['near'], p.get('country'))
            place = {k: v for k, v in found.items() if k != 'point'} if found else {
                'city': p['near'], 'state': None, 'label': p['near'], 'country': None, 'unit': None,
                'kind': None, 'unknown': True}
            point = found['point'] if found else None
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
        }
        if not rows:
            data['help'] = self._help(mode, p, place, point, request)
        return Response(data)

    def _help(self, mode, p, place, point, request):
        out = {'nearest': [], 'other_mode': None, 'drop': []}
        if place and point:
            out['nearest'] = self._nearest(mode, p, point, request)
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

    def _nearest(self, mode, p, point, request):
        lat, lng = map(float, point)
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


class PlaceSuggestionsView(APIView):
    """Where suggestions: cities with cars first (with counts), then real towns, ZIP and postal
    areas, states and provinces that start with what was typed."""

    permission_classes = (AllowAny,)
    authentication_classes = ()
    LIMIT = 8

    def get(self, request):
        q = ' '.join((request.query_params.get('q') or '').split())
        mode = 'buy' if request.query_params.get('mode') == 'buy' else 'rent'
        key = places.normalize(q)
        if len(key) < 2:
            return Response([])
        rows = (SaleListing.objects.filter(status__in=['active', 'under_offer']) if mode == 'buy'
                else publicly_listed(Vehicle.objects.all())).values_list('city', 'state', 'country')
        counts = Counter((c, places.state_code(s, k), k) for c, s, k in rows if c and places.normalize(c).startswith(key))
        out, seen = [], set()
        for (city, state, country), n in sorted(counts.items(), key=lambda x: (-x[1], x[0][0])):
            label = f'{city}, {state}' if state else city
            if label.lower() not in seen:
                seen.add(label.lower())
                out.append({'label': label, 'near': label, 'country': country, 'count': n, 'kind': 'city'})
        for kind, label, near, country in places.suggest(q, self.LIMIT):
            if label.lower() not in seen:
                seen.add(label.lower())
                out.append({'label': label, 'near': near, 'country': country, 'count': 0, 'kind': kind})
        return Response(out[:self.LIMIT])
