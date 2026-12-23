"""
Tax service: the only place rental tax is calculated.

Tax is 0 until configured. We deliberately ship no built-in rates. To enable,
set TAX_RATES_JSON to a JSON object of percent rates keyed by "COUNTRY" or
"COUNTRY-REGION" (the most specific key wins), e.g.
    TAX_RATES_JSON='{"CA-ON": "13", "US-CA": "0"}'
Rates must come from your tax adviser; see GO_LIVE_READINESS.md.
"""

import json
import os
from decimal import Decimal, ROUND_HALF_UP

from vrcrides.geo import normalize_region

CENTS = Decimal('0.01')


def _rates() -> dict:
    raw = os.getenv('TAX_RATES_JSON', '').strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return {str(k).upper(): Decimal(str(v)) for k, v in data.items()}


def tax_percent_for(country: str, region: str | None) -> Decimal:
    rates = _rates()
    country = (country or 'US').upper()
    code = normalize_region(country, region)
    if code and f'{country}-{code}' in rates:
        return rates[f'{country}-{code}']
    return rates.get(country, Decimal('0'))


def compute_tax(*, taxable: Decimal, country: str, region: str | None) -> tuple[Decimal, Decimal]:
    """Return (percent, amount) for a taxable amount in the car's currency."""
    percent = tax_percent_for(country, region)
    amount = (Decimal(taxable) * percent / Decimal('100')).quantize(CENTS, rounding=ROUND_HALF_UP)
    return percent, amount
