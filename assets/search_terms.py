"""How typed search words are understood: nicknames (Chevy, VW, Caddy, Olds, Merc), small typos
and city names, for both renting and buying."""

import difflib
import re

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
