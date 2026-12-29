"""
Single source of truth for booking pricing.

The quote endpoint and booking creation both call `compute_quote()`, so the
breakdown the renter sees is exactly what is stored on the booking and charged.
Clients never send a price, and the currency always comes from the car.

  subtotal        = sum of nightly prices (weekend rate on Sat/Sun pickup-days)
  addon_amount    = optional add-on package (must belong to the car)
  service_fee     = PLATFORM_SERVICE_FEE_PERCENT of (subtotal + add-on)  [renter pays, default 0%]
  tax             = bookings.tax.compute_tax(subtotal + add-on + service_fee)  [0 until configured]
  total           = subtotal + add-on + service_fee + tax  (the rental charge)
  deposit         = car's security deposit: a SEPARATE card hold, never in total
  commission      = PLATFORM_COMMISSION_PERCENT of (subtotal + add-on)  [owner pays, default 15%]
  owner_payout    = subtotal + add-on - commission
"""

import os
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from zoneinfo import ZoneInfo

from django.conf import settings

from .policy import late_pickup_text
from .tax import compute_tax

CENTS = Decimal('0.01')


def _q(value) -> Decimal:
    return Decimal(value).quantize(CENTS, rounding=ROUND_HALF_UP)


def rental_days(start_at, end_at, tz=None) -> int:
    """Each started 24 hours counts as one day, measured on the car's local clock, so a clock change never adds or
    removes a day (10:00 AM to 10:00 AM the next day is one day even when the clocks go back)."""
    if tz is not None:
        start_at = start_at.astimezone(tz).replace(tzinfo=None)
        end_at = end_at.astimezone(tz).replace(tzinfo=None)
    seconds = max(0, (end_at - start_at).total_seconds())
    return max(1, ceil(seconds / 86400))


DAY_RULE_TEXT = 'Each started 24 hours counts as one day.'


def service_fee_percent() -> Decimal:
    return Decimal(os.getenv('PLATFORM_SERVICE_FEE_PERCENT', '0'))


def commission_percent() -> Decimal:
    return Decimal(os.getenv('PLATFORM_COMMISSION_PERCENT', '15'))


def local_window(vehicle, start_date, end_date) -> tuple[datetime, datetime]:
    """Pickup and return datetimes for date-based requests, in the car's time zone."""
    tz = ZoneInfo(vehicle.timezone or 'UTC')
    hour = time(hour=settings.PICKUP_HOUR_LOCAL)
    return datetime.combine(start_date, hour, tzinfo=tz), datetime.combine(end_date, hour, tzinfo=tz)


@dataclass
class Quote:
    currency: str
    days: int
    daily_rate: str
    weekend_rate: str | None
    weekday_days: int
    weekend_days: int
    subtotal: str
    addon_amount: str
    service_fee: str
    service_fee_percent: str
    tax: str
    tax_percent: str
    total: str
    deposit: str
    commission_percent: str
    commission_amount: str
    owner_payout: str
    cancellation_policy: str
    instant_book: bool
    min_days: int
    timezone: str
    start_at: str
    end_at: str
    # Set when pickup is under the deposit lead time: the deposit is held now and what canceling returns.
    late_pickup_text: str = ''
    # Legacy keys kept for older clients.
    base_price: str = ''
    day_rule_text: str = DAY_RULE_TEXT

    def as_dict(self) -> dict:
        return asdict(self)

    def public_dict(self) -> dict:
        """What a renter sees (no owner commission or payout)."""
        data = self.as_dict()
        for key in ('commission_percent', 'commission_amount', 'owner_payout'):
            data.pop(key, None)
        return data


class PricingError(ValueError):
    pass


def compute_quote(*, vehicle, start_at, end_at, package=None) -> Quote:
    if vehicle.daily_rate is None or Decimal(vehicle.daily_rate) <= 0:
        raise PricingError('This car has no daily rate yet.')
    if end_at <= start_at:
        raise PricingError('Return must be after pickup.')

    tz = ZoneInfo(vehicle.timezone or 'UTC')
    days = rental_days(start_at, end_at, tz)
    daily = Decimal(vehicle.daily_rate)
    weekend = Decimal(vehicle.weekend_rate) if vehicle.weekend_rate else None
    local_start = start_at.astimezone(tz)
    weekend_days = 0
    subtotal = Decimal('0')
    for i in range(days):
        day = (local_start + timedelta(days=i)).date()
        if weekend is not None and day.weekday() >= 5:
            weekend_days += 1
            subtotal += weekend
        else:
            subtotal += daily
    subtotal = _q(subtotal)

    addon = Decimal('0')
    if package is not None:
        if package.vehicle_id != vehicle.id or not package.is_active:
            raise PricingError('That add-on is not available for this car.')
        addon = _q(package.base_price)

    owner_revenue = subtotal + addon
    fee_pct = service_fee_percent()
    service_fee = _q(owner_revenue * fee_pct / Decimal('100'))
    tax_pct, tax = compute_tax(taxable=owner_revenue + service_fee, country=vehicle.country, region=vehicle.state)
    total = _q(owner_revenue + service_fee + tax)
    comm_pct = commission_percent()
    commission = _q(owner_revenue * comm_pct / Decimal('100'))
    owner_payout = _q(owner_revenue - commission)

    return Quote(
        currency=vehicle.currency,
        days=days,
        daily_rate=str(_q(daily)),
        weekend_rate=str(_q(weekend)) if weekend is not None else None,
        weekday_days=days - weekend_days,
        weekend_days=weekend_days,
        subtotal=str(subtotal),
        addon_amount=str(_q(addon)),
        service_fee=str(service_fee),
        service_fee_percent=str(fee_pct),
        tax=str(tax),
        tax_percent=str(tax_pct),
        total=str(total),
        deposit=str(_q(vehicle.security_deposit or 0)),
        commission_percent=str(comm_pct),
        commission_amount=str(commission),
        owner_payout=str(owner_payout),
        cancellation_policy=vehicle.cancellation_policy,
        instant_book=bool(vehicle.instant_book),
        min_days=vehicle.min_days,
        timezone=vehicle.timezone or 'UTC',
        start_at=start_at.isoformat(),
        end_at=end_at.isoformat(),
        base_price=str(_q(daily)),
        late_pickup_text=late_pickup_text(policy=vehicle.cancellation_policy, start_at=start_at,
                                          currency=vehicle.currency, deposit=vehicle.security_deposit or 0),
    )


def snapshot_fields(quote: Quote) -> dict:
    """Booking fields copied from a quote so later car edits never change the booking."""
    return {
        'currency': quote.currency,
        'days': quote.days,
        'daily_rate': Decimal(quote.daily_rate),
        'weekend_rate': Decimal(quote.weekend_rate) if quote.weekend_rate else None,
        'subtotal': Decimal(quote.subtotal),
        'addon_amount': Decimal(quote.addon_amount),
        'service_fee': Decimal(quote.service_fee),
        'service_fee_percent': Decimal(quote.service_fee_percent),
        'tax_amount': Decimal(quote.tax),
        'tax_percent': Decimal(quote.tax_percent),
        'total_amount': Decimal(quote.total),
        'deposit_amount': Decimal(quote.deposit),
        'commission_percent': Decimal(quote.commission_percent),
        'commission_amount': Decimal(quote.commission_amount),
        'owner_payout_amount': Decimal(quote.owner_payout),
        'cancellation_policy': quote.cancellation_policy,
        'instant_book': quote.instant_book,
        'timezone': quote.timezone,
    }
