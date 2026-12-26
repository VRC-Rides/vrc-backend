"""How typed search words are understood: nicknames (Chevy, VW, Caddy, Olds, Merc), small typos
and city names, for both renting and buying."""

import difflib
import re

from vrcrides import places
from vrcrides.geocoding import CITY_CENTRES

# Common names people type for a make, lower-case -> the make as listings spell it.
MAKE_NICKNAMES = {
    'chevy': 'Chevrolet', 'chev': 'Chevrolet', 'vw': 'Volkswagen', 'volkswagon': 'Volkswagen',
    'caddy': 'Cadillac', 'caddie': 'Cadillac', 'olds': 'Oldsmobile', 'merc': 'Mercury',
    'benz': 'Mercedes-Benz', 'mercedes': 'Mercedes-Benz', 'bimmer': 'BMW', 'beemer': 'BMW',
    'poncho': 'Pontiac', 'alfa': 'Alfa Romeo', 'jag': 'Jaguar',
    'vette': 'Corvette', 'stang': 'Mustang', 'cuda': 'Barracuda', 't-bird': 'Thunderbird',
    'tbird': 'Thunderbird', 'bug': 'Beetle',
}

# Makes people search for even before anyone lists one, so typos still land on a real name.
KNOWN_MAKES = [
    'AMC', 'Alfa Romeo', 'Aston Martin', 'Austin-Healey', 'BMW', 'Buick', 'Cadillac', 'Chevrolet',
    'Chrysler', 'Datsun', 'DeLorean', 'DeSoto', 'Dodge', 'Ferrari', 'Fiat', 'Ford', 'GMC', 'Hudson',
    'International', 'Jaguar', 'Jeep', 'Lancia', 'Land Rover', 'Lincoln', 'Lotus', 'MG', 'Mercedes-Benz',
    'Mercury', 'Nash', 'Oldsmobile', 'Packard', 'Plymouth', 'Pontiac', 'Porsche', 'Rambler', 'Studebaker',
    'Toyota', 'Triumph', 'Volkswagen', 'Volvo',
]

CA_PROVINCES = {'ab', 'bc', 'mb', 'nb', 'nl', 'ns', 'nt', 'nu', 'on', 'pe', 'qc', 'sk', 'yt'}


def _clean(text):
    return ' '.join((text or '').replace(',', ' , ').split()).strip()


def closest(word, choices, cutoff=0.8):
    """The choice a typed word most likely means (case ignored), or None."""
    word = (word or '').strip().lower()
    if not word:
        return None
    lowered = {c.lower(): c for c in choices if c}
    if word in lowered:
        return lowered[word]
    if word in MAKE_NICKNAMES:
        return MAKE_NICKNAMES[word]
    if len(word) < 4:  # too short to guess a typo safely
        return None
    found = difflib.get_close_matches(word, list(lowered), n=1, cutoff=cutoff)
    return lowered[found[0]] if found else None


def make_name(text, makes):
    """A typed make ("chevy", "Chevrolet", "Chevrolte") as listings spell it; unchanged if unknown."""
    text = ' '.join((text or '').split())
    return closest(text, set(makes) | set(KNOWN_MAKES), cutoff=0.75) or text


def proper_make(text):
    """A make as people should see it: "ferrari" -> "Ferrari", "chevy" -> "Chevrolet", "alfa romeo" ->
    "Alfa Romeo". Makes we do not know keep their spelling, with a capital first letter if typed all lower-case."""
    text = ' '.join((text or '').split())
    if not text:
        return text
    lowered = text.lower()
    known = {m.lower(): m for m in KNOWN_MAKES}
    found = known.get(lowered) or (MAKE_NICKNAMES.get(lowered) if MAKE_NICKNAMES.get(lowered) in KNOWN_MAKES else None)
    if found:
        return found
    return text.title() if text == lowered else text


def proper_terms(terms):
    """Typed search terms as people should see them: "chevy impala" -> "Chevrolet Impala", "ferrari" -> "Ferrari".
    Makes get their proper name; other words typed all lower-case get a capital first letter (letters only,
    so "gt500" or "e-type" keep what was typed)."""
    out = []
    for term in terms:
        term = ' '.join((term or '').split())
        if not term:
            continue
        shown = term
        if term.lower() in {m.lower() for m in KNOWN_MAKES} or term.lower() in MAKE_NICKNAMES:
            shown = proper_make(term)
        elif term == term.lower() and re.fullmatch(r"[a-z]+(?: [a-z]+)*", term):
            shown = term.title()
        out.append(shown)
    return out


def understand(q, vocabulary):
    """Split a free-text search into terms that each must match, with nicknames and typos fixed.

    "chevy camro" -> ["Chevrolet", "Camaro"]. Multi-word names in the vocabulary
    ("Salt Lake City", "Alfa Romeo") are kept together."""
    text = ' '.join(re.sub(r'[,/]+', ' ', q or '').split())
    if not text:
        return []
    vocab = {v for v in vocabulary if v}
    whole = closest(text, vocab, cutoff=0.85)
    if whole:
        return [whole]
    words = text.split(' ')
    terms, i = [], 0
    while i < len(words):
        matched = None
        for size in (3, 2):  # try "salt lake city", then "alfa romeo"
            if i + size <= len(words):
                phrase = ' '.join(words[i:i + size])
                found = closest(phrase, vocab, cutoff=0.85)
                if found:
                    matched, i = found, i + size
                    break
        if not matched:
            matched = closest(words[i], vocab) or words[i]
            i += 1
        terms.append(matched)
    return terms


def city_names():
    return {city.title() if city != 'st. louis' else 'St. Louis' for _, city in CITY_CENTRES}


def resolve_place(text, listed_cities=()):
    """A typed place ("Boise", "seatle", "Toronto, ON") as (city, country) we can locate, or None.

    `listed_cities` is [(city, country)] of cities that have cars, preferred over the table."""
    text = _clean(text)
    if not text:
        return None
    parts = [p.strip() for p in text.split(',')]
    city_text = parts[0]
    hint = parts[1].lower() if len(parts) > 1 and parts[1] else ''
    wanted_country = 'CA' if hint in CA_PROVINCES or hint == 'canada' else ('US' if hint else None)
    candidates = {}
    for city, country in listed_cities:
        candidates.setdefault(city.lower(), set()).add(country)
    for country, city in CITY_CENTRES:
        candidates.setdefault(city, set()).add(country)
    key = city_text.lower()
    if key not in candidates:
        found = difflib.get_close_matches(key, list(candidates), n=1, cutoff=0.85)
        if not found:
            return None
        key = found[0]
    countries = candidates[key]
    country = wanted_country if wanted_country in countries else ('US' if 'US' in countries else min(countries))
    display = next((c for c, k in listed_cities if c.lower() == key), None) or (
        'St. Louis' if key == 'st. louis' else key.title())
    return display, country


# --- Any real town, ZIP or postal area, state or province -------------------------------------

MAX_CHOICES = 5
COUNTRY_WORDS = {'canada': 'CA', 'us': 'US', 'usa': 'US', 'united states': 'US'}


def _unit(country):
    return 'km' if country == 'CA' else 'mi'


def _town_place(town, extra=None):
    place = {'kind': 'town', 'city': town.name, 'state': town.state, 'country': town.country,
             'label': town.label, 'unit': _unit(town.country), 'point': (town.lat, town.lng)}
    place.update(extra or {})
    return place


def _state_place(state):
    return {'kind': 'state', 'city': None, 'state': state.code, 'country': state.country, 'label': state.name,
            'unit': _unit(state.country), 'point': (state.lat, state.lng), 'state_name': state.name}


def _choice(town):
    return {'label': town.label, 'near': town.label, 'country': town.country}


def _has_cars(town, listed):
    if not listed:
        return False
    key, code = places.normalize(town.name), town.state
    return any(places.normalize(c) == key and k == town.country and (not s or places.state_code(s, k) == code)
               for c, s, k in listed)


def _pick(towns, listed):
    """One town, or one with the other likely towns of that name as choices.

    Towns with cars come first, then the biggest. A name is only ambiguous when another town
    in a different state also has cars or is big enough that it may well be the one meant."""
    ranked = sorted(towns, key=lambda t: (not _has_cars(t, listed), -t.population))
    with_cars = [t for t in ranked if _has_cars(t, listed)]
    likely = with_cars if len(with_cars) == 1 else [
        t for t in ranked if t in with_cars or t.population >= places.CLEAR_POPULATION]
    seen, choices = set(), []
    for t in likely or ranked[:1]:
        if (t.state, t.country) not in seen:
            seen.add((t.state, t.country))
            choices.append(t)
    best = ranked[0]
    if len(choices) < 2:
        return _town_place(best)
    return _town_place(best, {'ambiguous': True, 'choices': [_choice(t) for t in choices[:MAX_CHOICES]]})


def _legacy_town(text, listed):
    """A typo or nickname of a city with cars or in the city table, as a town."""
    found = resolve_place(text, [(c, k) for c, _, k in listed])
    if not found:
        return []
    return places.towns_named(found[0], country=found[1]) or []


def resolve_where(text, listed=(), country=None):
    """What a typed Where means: a place dict, or None when unknown.

    {'kind': 'town'|'postal'|'state', 'city', 'state', 'country', 'label', 'unit', 'point': (lat, lng)},
    plus 'ambiguous' and 'choices' when a name belongs to several towns and none is clearly meant.
    `listed` is [(city, state, country)] of places that have cars; `country` is "US" or "CA" if known."""
    text = _clean(text)
    if not text:
        return None
    country = (country or '').upper() or None
    parts = [p.strip() for p in text.split(',')]
    first, second = parts[0], parts[1] if len(parts) > 1 else ''

    if places.is_postal_text(' '.join(parts)) or places.is_postal_text(first):
        hit = places.postal_for(' '.join(parts) if places.is_postal_text(' '.join(parts)) else first)
        if hit and (not country or hit.country == country):
            return {'kind': 'postal', 'city': hit.name, 'state': hit.state, 'country': hit.country,
                    'label': hit.label, 'unit': _unit(hit.country), 'point': (hit.lat, hit.lng)}

    if second:
        if second.lower() in COUNTRY_WORDS:
            country, second = COUNTRY_WORDS[second.lower()], ''
        else:
            state = places.state_for(second, country)
            if state:
                towns = places.towns_named(first, state.code, state.country) or [
                    t for t in places.similar_towns(first) if t.state == state.code]
                if towns:
                    return _town_place(towns[0])
                if places.normalize(first) == places.normalize(state.name):
                    return _state_place(state)
                return None
            return _legacy_place(text, listed, country)

    key = places.normalize(first)
    in_city_table = any(places.normalize(c) == key and (not country or k == country) for k, c in CITY_CENTRES)
    has_cars = any(places.normalize(c) == key for c, _, k in listed)
    state = places.state_for(first, country)
    if state and not (in_city_table or has_cars):
        return _state_place(state)
    towns = places.towns_named(first, country=country)
    if towns:
        return _pick(towns, listed)
    return _legacy_place(first, listed, country)


def _legacy_place(text, listed, country):
    name = _clean(text).split(',')[0]
    towns = _legacy_town(name, listed) or places.similar_towns(name)
    if country:
        towns = [t for t in towns if t.country == country] or towns
    if towns:
        return _pick(towns, listed)
    if len(name) >= 5:
        found = difflib.get_close_matches(places.normalize(name), list(places.data().states_by_name), n=1, cutoff=0.85)
        if found:
            return _state_place(places.data().states_by_name[found[0]][0])
    return None
