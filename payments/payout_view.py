"""What an owner sees for each payment on the payouts page: the real payout after refunds, and its state.

States: none (nothing is due: the card was never charged, the hold was released, or everything was refunded),
upcoming (due after the trip), on_hold (dispute, open damage claim, unresolved refund, suspended owner or an
admin hold), paid. The amount always comes from owner_share, which payout_amounts also uses to send the money.
"""

from decimal import Decimal

from .models import Payment, Refund

ZERO = Decimal('0.00')
CHARGED = (Payment.Status.SUCCEEDED, Payment.Status.REFUNDED, Payment.Status.SUCCESS)


def payout_view(payment: Payment) -> dict:
    from trips.models import DamageClaim

    from .services import owner_share

    charged = payment.status in CHARGED
    if payment.payout_status == Payment.PayoutStatus.PAID:
        # In the charge currency like every other row (the transfer may be in the settlement currency):
        # the owner's share, less the part of the transfer a lost dispute took back.
        amount = owner_share(payment)
        sent, back = payment.transfer_amount or ZERO, payment.transfer_reversed_amount or ZERO
        if sent > 0 and back > 0:
            amount = (amount * (sent - back) / sent).quantize(ZERO)
        return {'state': 'paid', 'amount': str(amount), 'text': 'Paid', 'charged': str(payment.amount)}
    if payment.status == Payment.Status.AUTHORIZED:
        return {'state': 'none', 'amount': str(ZERO), 'charged': str(ZERO),
                'text': 'Not charged yet: the card is held until the request is answered.'}
    share = owner_share(payment) if charged else ZERO
    if not charged or share <= 0:
        reason = ('No charge: the card hold was released' if payment.status == Payment.Status.CANCELED
                  else 'No charge' if not charged else 'Refunded in full')
        return {'state': 'none', 'amount': str(ZERO), 'text': f'No payout. {reason}.',
                'charged': str(payment.amount if charged else ZERO)}
    held = (payment.payout_hold or payment.dispute_status == Payment.DisputeStatus.OPEN
            or Refund.objects.filter(payment=payment, status=Refund.Status.FAILED).exists()
            or DamageClaim.objects.filter(booking_id=payment.booking_id, status=DamageClaim.Status.OPEN).exists()
            or bool(payment.organization_id and payment.organization.owner_id
                    and payment.organization.owner.suspended_at))
    if held:
        why = payment.payout_hold_reason or ('Payment disputed' if payment.dispute_status == 'open' else
                                             'Waiting for the damage claim decision')
        return {'state': 'on_hold', 'amount': str(share), 'text': f'On hold: {why}', 'charged': str(payment.amount)}
    return {'state': 'upcoming', 'amount': str(share), 'text': 'Sent after the trip ends'
            if not payment.payout_due_at else 'Upcoming', 'charged': str(payment.amount),
            'due_at': payment.payout_due_at}


def payout_totals(payments) -> dict:
    totals = {'upcoming': ZERO, 'on_hold': ZERO, 'paid': ZERO}
    for p in payments:
        view = payout_view(p)
        if view['state'] in totals:
            totals[view['state']] += Decimal(view['amount'])
    return {k: str(v) for k, v in totals.items()}
