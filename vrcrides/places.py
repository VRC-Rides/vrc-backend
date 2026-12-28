"""Offline list of US and Canadian towns, ZIP codes, postal areas (first 3 characters),
states and provinces, built from GeoNames (CC BY 4.0, see DATA_CREDITS.md).

Loaded on first use and kept in memory. Coordinates are already rounded to 2 decimals and
only ever stand for a town or area centre, never a street address."""

import bisect
import gzip
import json
import re
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / 'data' / 'places.json.gz'

US_ZIP = re.compile(r'^\d{5}(-\d{4})?$')
CA_POSTAL = re.compile(r'^[a-z]\d[a-z]\s?(\d[a-z]\d)?$')
CLEAR_POPULATION = 15000  # a same-name town this big (or with cars) makes a name ambiguous


def normalize(text) -> str:
    text = (text or '').lower().replace('.', '').replace("'", '').replace('-', ' ')
    text = re.sub(r'\bsaint\b', 'st', text)
    text = re.sub(r'\bmount\b', 'mt', text)
    return ' '.join(text.split())


class Town:
    __slots__ = ('name', 'state', 'country', 'lat', 'lng', 'population', 'norm')

    def __init__(self, name, state, country, lat, lng, population):
        self.name, self.state, self.country = name, state, country
        self.lat, self.lng, self.population = lat, lng, population
        self.norm = normalize(name)

    @property
    def label(self):
        return f'{self.name}, {self.state}'


class State:
    __slots__ = ('code', 'name', 'country', 'lat', 'lng')

    def __init__(self, code, name, country, lat, lng):
        self.code, self.name, self.country, self.lat, self.lng = code, name, country, lat, lng


class Postal:
    __slots__ = ('code', 'name', 'state', 'country', 'lat', 'lng')

    def __init__(self, code, name, state, country, lat, lng):
        self.code, self.name, self.state, self.country, self.lat, self.lng = code, name, state, country, lat, lng

    @property
    def label(self):
        return f'{self.name}, {self.state}'


class Places:
    def __init__(self):
        with gzip.open(DATA_FILE, 'rt', encoding='utf-8') as fh:
            raw = json.load(fh)
        self.states = [State(*row) for row in raw['states']]
        self.towns = [Town(*row) for row in raw['towns']]  # biggest first
        self.postal = {}
        for row in raw['postal']:
            self.postal.setdefault(row[0].replace(' ', '').lower(), Postal(*row))
        self.states_by_code = {(s.country, s.code): s for s in self.states}
        self.states_by_name = {}
        for s in self.states:
            self.states_by_name.setdefault(normalize(s.name), []).append(s)
        self.by_name = {}
        for t in self.towns:
            self.by_name.setdefault(t.norm, []).append(t)
        self.sorted_names = sorted(self.by_name)
        self.sorted_postal = sorted(self.postal)
        self.names_by_initial = {}
        for name in self.by_name:
            self.names_by_initial.setdefault(name[:1], []).append(name)


@lru_cache(maxsize=1)
def data() -> Places:
    return Places()


def state_for(text, country=None):
    """A state or province from its code ("ID") or name ("Idaho"), or None."""
    key = normalize(text)
    if not key:
        return None
    found = []
    if len(key) == 2:
        found = [s for s in data().states if s.code.lower() == key]
    found = found or data().states_by_name.get(key, [])
    if country:
        found = [s for s in found if s.country == country.upper()] or found
    return found[0] if found else None


def state_code(text, country=None) -> str:
    """"Idaho" or "id" -> "ID"; unknown text comes back as typed."""
    found = state_for(text, country)
    return found.code if found else (text or '').strip()


def towns_named(name, state=None, country=None):
    """Towns with this exact name (accents, dots and case ignored), biggest first."""
    found = data().by_name.get(normalize(name), [])
    if country:
        found = [t for t in found if t.country == country.upper()]
    if state:
        found = [t for t in found if t.state == state]
    return found


def country_at(lat, lng) -> str | None:
    """'US' or 'CA' for a position: the country of the nearest state or province centre (good enough near
    the border for choosing miles or km), or None far from both."""
    best = None
    for st in data().states:
        d = (st.lat - lat) ** 2 + ((st.lng - lng) * 0.7) ** 2
        if best is None or d < best[0]:
            best = (d, st.country)
    return best[1] if best and best[0] < 400 else None


def postal_for(text):
    """A ZIP code or Canadian postal code/area as a Postal, or None."""
    key = (text or '').strip().lower()
    if US_ZIP.match(key):
        return data().postal.get(key[:5])
    if CA_POSTAL.match(key):
        return data().postal.get(key.replace(' ', '')[:3])
    return None


def is_postal_text(text) -> bool:
    key = (text or '').strip().lower()
    return bool(US_ZIP.match(key) or CA_POSTAL.match(key))


def similar_towns(name, cutoff=0.85):
    """Towns whose name is a close spelling of `name` (one small typo), biggest first."""
    import difflib

    key = normalize(name)
    if len(key) < 5:
        return []
    pool = [n for n in data().names_by_initial.get(key[:1], []) if abs(len(n) - len(key)) <= 2]
    found = difflib.get_close_matches(key, pool, n=1, cutoff=cutoff)
    return data().by_name[found[0]] if found else []


def _is_district(town) -> bool:
    """A city district listed as a town ("Mercier-Hochelaga-Maisonneuve"): shown after ordinary towns."""
    name = town.norm
    return town.name.count('-') >= 2 and not name.startswith('st ')


def suggest(prefix, limit=8):
    """Towns, ZIP/postal codes and states starting with `prefix`: a list of (kind, label, near, country).
    Towns are ordered by population, with city districts after ordinary towns."""
    p = data()
    key = normalize(prefix)
    if len(key) < 2:
        return []
    out = []
    raw = (prefix or '').strip().lower().replace(' ', '')
    if raw[:1].isdigit():
        if len(raw) >= 3:
            i = bisect.bisect_left(p.sorted_postal, raw)
            for code in p.sorted_postal[i:i + 3]:
                if not code.startswith(raw):
                    break
                hit = p.postal[code]
                out.append(('postal', f'{code.upper()}, {hit.label}', code.upper(), hit.country))
        return out
    if CA_POSTAL.match(raw[:3]) and len(raw) >= 3 and raw[1].isdigit():
        hit = p.postal.get(raw[:3])
        if hit:
            out.append(('postal', f'{raw[:3].upper()}, {hit.label}', raw[:3].upper(), hit.country))
    for s in p.states:
        if normalize(s.name).startswith(key):
            out.append(('state', s.name, s.name, s.country))
    i = bisect.bisect_left(p.sorted_names, key)
    j = bisect.bisect_right(p.sorted_names, key + '\uffff')
    towns = []
    for name in p.sorted_names[i:j]:
        towns.extend(p.by_name[name])
    towns.sort(key=lambda t: (_is_district(t), -t.population))
    out.extend(('town', t.label, t.label, t.country) for t in towns[:limit])
    return out
