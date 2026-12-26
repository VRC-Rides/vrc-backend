"""
Country, currency, era and time-zone rules (one place for each).

- Currency comes from the car's country: US = USD, CA = CAD. Never user-chosen.
- Era comes from the model year (see `era_for_year`).
- Default time zone comes from the state/province; owners may override it.
"""

import re

SUPPORTED_COUNTRIES = ('US', 'CA')

CURRENCY_BY_COUNTRY = {'US': 'USD', 'CA': 'CAD'}


def currency_for_country(country: str | None) -> str:
    return CURRENCY_BY_COUNTRY.get((country or 'US').upper(), 'USD')


# The one definition of the eras, used by search, the About page and both apps (via /api/meta/regions/
# and the search choices). Years are inclusive; None means open-ended.
ERAS = [
    {'code': 'vintage', 'label': 'Vintage', 'years': 'Before 1946', 'year_min': None, 'year_max': 1945},
    {'code': 'classic', 'label': 'Classic', 'years': '1946 to 1979', 'year_min': 1946, 'year_max': 1979},
    {'code': 'retro', 'label': 'Retro', 'years': '1980 to 2000', 'year_min': 1980, 'year_max': 2000},
    {'code': 'modern', 'label': 'Modern', 'years': '2001 and newer', 'year_min': 2001, 'year_max': None},
]


def era_for_year(year: int | None) -> str | None:
    """The era code for a model year (see ERAS)."""
    if not year:
        return None
    year = int(year)
    for era in ERAS:
        if (era['year_min'] is None or year >= era['year_min']) and (era['year_max'] is None or year <= era['year_max']):
            return era['code']
    return None


# code -> (name, default IANA time zone)
US_STATES = {
    'AL': ('Alabama', 'America/Chicago'), 'AK': ('Alaska', 'America/Anchorage'),
    'AZ': ('Arizona', 'America/Phoenix'), 'AR': ('Arkansas', 'America/Chicago'),
    'CA': ('California', 'America/Los_Angeles'), 'CO': ('Colorado', 'America/Denver'),
    'CT': ('Connecticut', 'America/New_York'), 'DE': ('Delaware', 'America/New_York'),
    'DC': ('District of Columbia', 'America/New_York'), 'FL': ('Florida', 'America/New_York'),
    'GA': ('Georgia', 'America/New_York'), 'HI': ('Hawaii', 'Pacific/Honolulu'),
    'ID': ('Idaho', 'America/Boise'), 'IL': ('Illinois', 'America/Chicago'),
    'IN': ('Indiana', 'America/Indiana/Indianapolis'), 'IA': ('Iowa', 'America/Chicago'),
    'KS': ('Kansas', 'America/Chicago'), 'KY': ('Kentucky', 'America/New_York'),
    'LA': ('Louisiana', 'America/Chicago'), 'ME': ('Maine', 'America/New_York'),
    'MD': ('Maryland', 'America/New_York'), 'MA': ('Massachusetts', 'America/New_York'),
    'MI': ('Michigan', 'America/Detroit'), 'MN': ('Minnesota', 'America/Chicago'),
    'MS': ('Mississippi', 'America/Chicago'), 'MO': ('Missouri', 'America/Chicago'),
    'MT': ('Montana', 'America/Denver'), 'NE': ('Nebraska', 'America/Chicago'),
    'NV': ('Nevada', 'America/Los_Angeles'), 'NH': ('New Hampshire', 'America/New_York'),
    'NJ': ('New Jersey', 'America/New_York'), 'NM': ('New Mexico', 'America/Denver'),
    'NY': ('New York', 'America/New_York'), 'NC': ('North Carolina', 'America/New_York'),
    'ND': ('North Dakota', 'America/Chicago'), 'OH': ('Ohio', 'America/New_York'),
    'OK': ('Oklahoma', 'America/Chicago'), 'OR': ('Oregon', 'America/Los_Angeles'),
    'PA': ('Pennsylvania', 'America/New_York'), 'RI': ('Rhode Island', 'America/New_York'),
    'SC': ('South Carolina', 'America/New_York'), 'SD': ('South Dakota', 'America/Chicago'),
    'TN': ('Tennessee', 'America/Chicago'), 'TX': ('Texas', 'America/Chicago'),
    'UT': ('Utah', 'America/Denver'), 'VT': ('Vermont', 'America/New_York'),
    'VA': ('Virginia', 'America/New_York'), 'WA': ('Washington', 'America/Los_Angeles'),
    'WV': ('West Virginia', 'America/New_York'), 'WI': ('Wisconsin', 'America/Chicago'),
    'WY': ('Wyoming', 'America/Denver'),
}

CA_PROVINCES = {
    'AB': ('Alberta', 'America/Edmonton'), 'BC': ('British Columbia', 'America/Vancouver'),
    'MB': ('Manitoba', 'America/Winnipeg'), 'NB': ('New Brunswick', 'America/Moncton'),
    'NL': ('Newfoundland and Labrador', 'America/St_Johns'), 'NS': ('Nova Scotia', 'America/Halifax'),
    'NT': ('Northwest Territories', 'America/Yellowknife'), 'NU': ('Nunavut', 'America/Iqaluit'),
    'ON': ('Ontario', 'America/Toronto'), 'PE': ('Prince Edward Island', 'America/Halifax'),
    'QC': ('Quebec', 'America/Toronto'), 'SK': ('Saskatchewan', 'America/Regina'),
    'YT': ('Yukon', 'America/Whitehorse'),
}

REGIONS = {'US': US_STATES, 'CA': CA_PROVINCES}
DEFAULT_TZ = {'US': 'America/New_York', 'CA': 'America/Toronto'}


def normalize_region(country: str, region: str | None) -> str | None:
    """Return the 2-letter state/province code for a code or full name, else None."""
    if not region:
        return None
    table = REGIONS.get((country or '').upper(), {})
    value = region.strip()
    if value.upper() in table:
        return value.upper()
    for code, (name, _tz) in table.items():
        if name.lower() == value.lower():
            return code
    return None


def default_timezone_for(country: str | None, region: str | None) -> str:
    country = (country or 'US').upper()
    code = normalize_region(country, region)
    if code:
        return REGIONS[country][code][1]
    return DEFAULT_TZ.get(country, 'UTC')


_US_ZIP = re.compile(r'^\d{5}(-\d{4})?$')
_CA_POSTAL = re.compile(r'^[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z] ?\d[ABCEGHJ-NPRSTV-Z]\d$', re.IGNORECASE)


def valid_postal_code(country: str, code: str) -> bool:
    if not code:
        return True
    if (country or '').upper() == 'CA':
        return bool(_CA_POSTAL.match(code.strip()))
    return bool(_US_ZIP.match(code.strip()))


def regions_payload() -> dict:
    return {
        country: [{'code': code, 'name': name, 'timezone': tz} for code, (name, tz) in sorted(table.items())]
        for country, table in REGIONS.items()
    }
