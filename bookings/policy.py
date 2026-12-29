"""
Cancellation refund rules (one place).

Flexible: 100% until 24 hours before pickup, then 50%.
Strict:   100% until 7 days before, 50% until 48 hours before, then 0%.
No refund once pickup time has passed.
Owner or admin cancellation: always 100%.

Percentages apply to what the renter actually paid for the rental and has not
already had refunded. The security deposit is a separate hold and is released
on any cancellation.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone

CENTS = Decimal('0.01')

FULL = Decimal('100')
HALF = Decimal('50')
NONE = Decimal('0')


@dataclass
class RefundPreview:
    percent: Decimal
    amount: Decimal
    paid: Decimal
    currency: str
    rule: str

    def as_dict(self) -> dict:
        return {
            'refund_percent': str(self.percent),
            'refund_amount': str(self.amount),
            'paid_amount': str(self.paid),
            'currency': self.currency,
            'rule': self.rule,
        }


def refund_percent(*, policy: str, start_at, cancelled_by: str, now=None) -> tuple[Decimal, str]:
    now = now or timezone.now()
    if cancelled_by in ('owner', 'admin', 'system'):
        return FULL, f'Cancelled by {cancelled_by}: full refund.'
    if now >= start_at:
        return NONE, 'Pickup time has passed: no refund.'
    before = start_at - now
    if policy == 'strict':
        if before >= timedelta(days=7):
            return FULL, 'Strict policy, 7+ days before pickup: full refund.'
        if before >= timedelta(hours=48):
            return HALF, 'Strict policy, 48 hours to 7 days before pickup: 50% refund.'
        return NONE, 'Strict policy, under 48 hours before pickup: no refund.'
    if before >= timedelta(hours=24):
        return FULL, 'Flexible policy, 24+ hours before pickup: full refund.'
    return HALF, 'Flexible policy, under 24 hours before pickup: 50% refund.'


def preview_refund(booking, *, cancelled_by: str, now=None) -> RefundPreview:
    from payments.models import Payment

    paid = Decimal('0')
    payment = (
        Payment.objects.filter(booking=booking, status__in=[Payment.Status.SUCCEEDED, Payment.Status.REFUNDED])
        .order_by('-id')
        .first()
    )
    if payment is not None:
        paid = (payment.amount - payment.refunded_amount).quantize(CENTS)
    percent, rule = refund_percent(
        policy=booking.cancellation_policy, start_at=booking.start_at, cancelled_by=cancelled_by, now=now
    )
    amount = (paid * percent / Decimal('100')).quantize(CENTS, rounding=ROUND_HALF_UP)
    if payment is None:
        rule = 'Nothing has been charged yet: no refund needed.'
    return RefundPreview(percent=percent, amount=amount, paid=paid, currency=booking.currency, rule=rule)


def late_pickup_text(*, policy: str, start_at, currency: str, deposit, now=None) -> str:
    """For a pickup closer than the deposit lead time: the deposit is held now and what canceling returns, from
    the real policy. Empty for a pickup further away (or already past)."""
    from datetime import timedelta as _td

    from django.conf import settings

    from notifications.emails import money_text

    now = now or timezone.now()
    lead = settings.DEPOSIT_AUTH_LEAD_HOURS
    if not (now < start_at < now + _td(hours=lead)):
        return ''
    percent, _rule = refund_percent(policy=policy, start_at=start_at, cancelled_by='renter', now=now)
    if percent <= 0:
        cancel = 'canceling returns no refund'
    else:
        cancel = f'canceling returns {percent.quantize(Decimal("1")) if percent == percent.to_integral_value() else percent}% of what you paid'
    if deposit and Decimal(str(deposit)) > 0:
        return (f'Pickup is less than {lead} hours away. We hold the {money_text(currency, deposit)} deposit on your '
                f'card now, and {cancel}.')
    return f'Pickup is less than {lead} hours away, so {cancel}.'
