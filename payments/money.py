"""One calculation for what a booking's money comes to, used everywhere money is shown or sent.

The admin Overview, the admin booking page, the Money lists, the owner's earnings and trip pages, the emails
and the payout itself all read these functions, so they can never disagree.

Rules:
- Only money really charged counts: a card hold that is not captured ("Held") is not money taken.
- Commission and the owner's share are counted on the money kept after refunds: each refund lowers both in
  proportion (a half refund halves them, a full refund makes both zero). The owner's share is the amount the
  payout sends (services.owner_share).
- Amounts in different currencies are never added together: totals are kept per currency.
- Damage claim money taken from the deposit goes to the owner on top of the trip payout (ClaimTransfer).
"""

from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal('0.00')
CHARGED_STATUSES = ('succeeded', 'success', 'refunded')


def q(value) -> Decimal:
    return Decimal(value or 0).quantize(ZERO, rounding=ROUND_HALF_UP)


def is_charged(payment) -> bool:
    return payment.status in CHARGED_STATUSES


def payment_split(payment) -> dict:
    """What one payment comes to now, in its own currency."""
    from .services import owner_share

    currency = (payment.currency or 'USD').upper()
    if not is_charged(payment) or not payment.amount:
        held = payment.status == 'authorized'
        return {'currency': currency, 'charged': ZERO, 'held': q(payment.amount) if held else ZERO,
                'refunded': ZERO, 'kept': ZERO, 'commission': ZERO, 'owner_share': ZERO}
    amount = q(payment.amount)
    refunded = min(q(payment.refunded_amount), amount)
    kept = amount - refunded
    share = owner_share(payment)
    commission = q(payment.commission_amount * kept / amount)
    return {'currency': currency, 'charged': amount, 'held': ZERO, 'refunded': refunded, 'kept': kept,
            'commission': commission, 'owner_share': share}


def claim_money(booking) -> dict | None:
    """The decided damage claim money for a booking: what was taken from the deposit and where it stands."""
    from trips.models import DamageClaim

    claim = DamageClaim.objects.filter(booking=booking).order_by('-id').first()
    if claim is None:
        return None
    transfer = getattr(claim, 'transfer', None)
    return {
        'claim_id': claim.id, 'status': claim.status, 'requested': q(claim.amount_requested),
        'taken': q(claim.capture_amount), 'currency': (booking.currency or 'USD').upper(),
        'transfer_status': transfer.status if transfer else '',
        'transfer_text': transfer_text(transfer) if transfer else '',
    }


def transfer_text(transfer) -> str:
    from .models import ClaimTransfer

    return {
        ClaimTransfer.Status.PENDING: 'Being sent to the owner',
        ClaimTransfer.Status.PROCESSING: 'Being sent to the owner',
        ClaimTransfer.Status.SENT: 'Sent to the owner',
        ClaimTransfer.Status.FAILED: 'Not sent yet: our team is retrying',
    }.get(transfer.status, '')


def booking_split(booking) -> dict:
    """The booking's money from all its payments (one booking has one currency)."""
    payments = list(booking.payments.all())
    total = {'currency': (booking.currency or 'USD').upper(), 'charged': ZERO, 'held': ZERO, 'refunded': ZERO,
             'kept': ZERO, 'commission': ZERO, 'owner_share': ZERO}
    charged_any = False
    for p in payments:
        s = payment_split(p)
        charged_any = charged_any or is_charged(p)
        for key in ('charged', 'held', 'refunded', 'kept', 'commission', 'owner_share'):
            total[key] += s[key]
    if not charged_any:
        # Nothing charged yet: the expected figures while the booking is live (request, card held, confirmed);
        # a declined, expired or canceled booking that was never charged comes to nothing.
        live = booking.status in ('requested', 'held', 'awaiting_payment', 'confirmed', 'in_progress')
        total['commission'] = q(booking.commission_amount) if live else ZERO
        total['owner_share'] = q(booking.owner_payout_amount) if live else ZERO
        total['expected'] = live
    else:
        total['expected'] = False
    claim = claim_money(booking)
    total['claim_taken'] = claim['taken'] if claim else ZERO
    total['claim'] = claim
    return total


def refunded(booking) -> Decimal:
    """What was refunded to the renter, read from the payments. The booking row's own refund_amount is only a
    copy and can be out of date; it is used only for a booking that has no payment at all."""
    payments = list(booking.payments.all())
    if not payments:
        return q(booking.refund_amount or 0)
    return sum((payment_split(p)['refunded'] for p in payments), ZERO)


def as_text(split: dict) -> dict:
    """The same numbers as strings for an API response."""
    out = {}
    for key, value in split.items():
        if isinstance(value, Decimal):
            out[key] = str(value)
        elif isinstance(value, dict):
            out[key] = as_text(value)
        else:
            out[key] = value
    return out


def totals_by_currency(payments, *, payouts_paid=None) -> list[dict]:
    """Charged, refunded, kept and commission per currency, plus owner payouts sent (from payouts_paid)."""
    rows: dict[str, dict] = {}

    def row(currency):
        return rows.setdefault(currency, {'currency': currency, 'charged': ZERO, 'refunded': ZERO, 'kept': ZERO,
                                          'commission': ZERO, 'payouts_paid': ZERO})

    for p in payments:
        if not is_charged(p):
            continue
        s = payment_split(p)
        r = row(s['currency'])
        for key in ('charged', 'refunded', 'kept', 'commission'):
            r[key] += s[key]
    from .payout_view import payout_view

    for p in payouts_paid or ():
        view = payout_view(p)
        if view['state'] == 'paid':
            row((p.currency or 'USD').upper())['payouts_paid'] += Decimal(view['amount'])
    return [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()}
            for _, r in sorted(rows.items())]
