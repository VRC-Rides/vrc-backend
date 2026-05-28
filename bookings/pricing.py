"""
Single source of truth for booking pricing.

Both the quote endpoint (GET /api/bookings/quote/) and booking creation use
`compute_quote()`, so the breakdown the customer sees before paying is exactly
what the server charges. Clients never send a price.

Fees are env-configurable and default to zero, so enabling them is an explicit
business decision rather than a hidden markup:
  PLATFORM_SERVICE_FEE_PERCENT  — percent of subtotal added as a service fee
  BOOKING_DEPOSIT_FLAT          — flat refundable deposit added to the total
"""

import os
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP
from math import ceil


CENTS = Decimal("0.01")


def _q(value: Decimal) -> Decimal:
    return value.quantize(CENTS, rounding=ROUND_HALF_UP)


def rental_days(start_at, end_at) -> int:
    seconds = max(0, (end_at - start_at).total_seconds())
    return max(1, ceil(seconds / 86400))


@dataclass
class Quote:
    base_price: str
    days: int
    subtotal: str
    service_fee: str
    deposit: str
    total: str
    currency: str

    def as_dict(self) -> dict:
        return asdict(self)


def _service_fee_percent() -> Decimal:
    return Decimal(os.getenv("PLATFORM_SERVICE_FEE_PERCENT", "0"))


def _deposit_flat() -> Decimal:
    return Decimal(os.getenv("BOOKING_DEPOSIT_FLAT", "0"))


def compute_quote(*, package, start_at, end_at, currency: str = "USD") -> Quote:
    base = Decimal(package.base_price)
    days = rental_days(start_at, end_at)
    subtotal = _q(base * Decimal(days))
    service_fee = _q(subtotal * _service_fee_percent() / Decimal("100"))
    deposit = _q(_deposit_flat())
    total = _q(subtotal + service_fee + deposit)
    return Quote(
        base_price=str(_q(base)),
        days=days,
        subtotal=str(subtotal),
        service_fee=str(service_fee),
        deposit=str(deposit),
        total=str(total),
        currency=currency,
    )


def compute_total_amount(*, package, start_at, end_at) -> Decimal:
    """Authoritative grand total (Decimal) used when saving a Booking."""
    quote = compute_quote(package=package, start_at=start_at, end_at=end_at)
    return Decimal(quote.total)
