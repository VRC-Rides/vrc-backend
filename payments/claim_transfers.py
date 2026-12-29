"""Damage claim money to the owner: sent automatically, once only, with safe retries.

When an admin approves a claim, the amount taken from the renter's deposit is recorded as a ClaimTransfer
and sent to the owner's Stripe account as a transfer:

- Once only: the row is claimed with a conditional update (one worker at a time), the Stripe idempotency key
  is stable (claim-<claim id>-transfer), and after any failure the next try first looks for a transfer an
  earlier try created (tagged with claim_transfer_id) before a new key is ever used.
- Safe retries: a failure is recorded and retried by the payout sweep (payments.tasks.release_due_payouts)
  up to MAX_AUTO_ATTEMPTS, then waits for an admin, who sees it in Money with a Retry button.
- The transfer goes in the settlement currency of the booking's charge, like the trip payout.
"""

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import ClaimTransfer, Payment

logger = logging.getLogger(__name__)

MAX_AUTO_ATTEMPTS = 6
STALE_MINUTES = 30
# Spread over about three days: live Stripe keeps captured money pending for a couple of days before a
# transfer can draw on it, so quick retries alone would all fail the same way.
RETRY_STEPS_MINUTES = (15, 60, 6 * 60, 24 * 60, 48 * 60)


def retry_delay(attempts: int) -> timedelta:
    return timedelta(minutes=RETRY_STEPS_MINUTES[min(max(attempts, 1), len(RETRY_STEPS_MINUTES)) - 1])


def held_reason(transfer: ClaimTransfer) -> str:
    """Why the money must wait, like the trip payout: a suspended owner or an open card dispute."""
    owner = transfer.organization.owner if transfer.organization_id else None
    if owner is not None and owner.suspended_at:
        return 'The owner is suspended, so the money waits until an admin restores the owner.'
    if Payment.objects.filter(booking_id=transfer.booking_id, dispute_status=Payment.DisputeStatus.OPEN).exists():
        return 'The renter disputed the card charge for this trip, so the money waits for the dispute.'
    return ''


def start_claim_transfer(claim) -> ClaimTransfer | None:
    """Record the transfer for a decided claim (inside the decision's transaction) and send it after commit."""
    amount = Decimal(claim.capture_amount or 0)
    if amount <= 0:
        return None
    booking = claim.booking
    transfer, created = ClaimTransfer.objects.get_or_create(
        claim=claim,
        defaults={'booking': booking, 'organization_id': booking.vehicle.organization_id, 'amount': amount,
                  'currency': (booking.currency or 'USD').upper()},
    )
    if created:
        transaction.on_commit(lambda: send_claim_transfer(transfer.pk))
    return transfer


def _claim(transfer_id) -> bool:
    stale = timezone.now() - timedelta(minutes=STALE_MINUTES)
    claimable = Q(status__in=[ClaimTransfer.Status.PENDING, ClaimTransfer.Status.FAILED]) | Q(
        status=ClaimTransfer.Status.PROCESSING, started_at__lt=stale)
    return ClaimTransfer.objects.filter(claimable, pk=transfer_id).update(
        status=ClaimTransfer.Status.PROCESSING, started_at=timezone.now(), attempts=F('attempts') + 1,
        updated_at=timezone.now()) == 1


def _key(transfer: ClaimTransfer) -> str:
    from .services import _versioned

    return _versioned(f'claim-{transfer.claim_id}-transfer', transfer.key_version)


def _rental_payment(transfer: ClaimTransfer) -> Payment | None:
    return (Payment.objects.filter(booking_id=transfer.booking_id, status__in=('succeeded', 'success', 'refunded'))
            .order_by('id').first())


def _existing(adapter, transfer: ClaimTransfer) -> dict | None:
    if not hasattr(adapter, 'list_transfers'):
        return None
    from .services import PaymentError

    found = [t for t in adapter.list_transfers(transfer_group=f'booking-{transfer.booking_id}')
             if str((t.get('metadata') or {}).get('claim_transfer_id')) == str(transfer.id)]
    if len(found) > 1:
        raise PaymentError(f'{len(found)} transfers already exist for claim transfer {transfer.id}; check Stripe.')
    return found[0] if found else None


def send_claim_transfer(transfer_id) -> ClaimTransfer:
    """Send one claim transfer. Never sends twice: see the module notes."""
    from .services import PaymentError, _get_gateway_adapter, _q, _response_received, _to_transfer_currency

    if not _claim(transfer_id):
        return ClaimTransfer.objects.get(pk=transfer_id)
    transfer = ClaimTransfer.objects.select_related('organization__payment_settings', 'organization__owner').get(
        pk=transfer_id)
    try:
        held = held_reason(transfer)
        if held:
            raise PaymentError(held)
        payment = _rental_payment(transfer)
        gateway = payment.gateway if payment and payment.gateway else Payment.Gateway.STRIPE
        adapter = _get_gateway_adapter(gateway)
        existing = _existing(adapter, transfer) if transfer.attempts > 1 else None
        if existing is not None:
            sent = {'stripe_transfer_id': existing['id'], 'transfer_amount': _q(existing['amount']),
                    'transfer_currency': (existing.get('currency') or '').upper()}
        else:
            settings_obj = getattr(transfer.organization, 'payment_settings', None)
            if not settings_obj or not settings_obj.payouts_ready:
                raise PaymentError("The owner's payout account is not ready, so the money cannot be sent yet.")
            if payment is not None and payment.settlement_currency:
                amount = _q(_to_transfer_currency(payment, transfer.amount))
                currency = payment.settlement_currency.upper()
            else:
                amount, currency = transfer.amount, transfer.currency
            result = adapter.transfer_to_host(
                organization=transfer.organization, amount=amount, currency=currency,
                idempotency_key=_key(transfer), transfer_group=f'booking-{transfer.booking_id}',
                metadata={'claim_transfer_id': str(transfer.id), 'claim_id': str(transfer.claim_id),
                          'booking_id': str(transfer.booking_id)},
            )
            sent = {'stripe_transfer_id': result.get('id', ''), 'transfer_amount': amount,
                    'transfer_currency': currency}
    except Exception as exc:  # noqa: BLE001 - recorded; retried by the sweep, or by an admin
        bump = {'key_version': F('key_version') + 1} if _response_received(exc) else {}
        ClaimTransfer.objects.filter(pk=transfer.pk).update(
            status=ClaimTransfer.Status.FAILED, last_error=str(exc)[:2000],
            next_retry_at=timezone.now() + retry_delay(transfer.attempts), updated_at=timezone.now(), **bump)
        transfer.refresh_from_db()
        logger.warning('Claim transfer %s failed: %s', transfer.pk, exc)
        if transfer.attempts in (1, MAX_AUTO_ATTEMPTS):
            from .services import alert_admins

            tail = ('It is retried automatically.' if transfer.attempts < MAX_AUTO_ATTEMPTS else
                    'Automatic retries stopped. Retry it from Money once the cause is fixed.')
            alert_admins('Damage claim money not sent',
                         f'The {transfer.amount} {transfer.currency} taken for claim {transfer.claim_id} (booking '
                         f'{transfer.booking_id}) could not be sent to the owner: {exc}. {tail}',
                         booking_id=transfer.booking_id, claim_id=transfer.claim_id)
        return transfer
    ClaimTransfer.objects.filter(pk=transfer.pk).update(
        status=ClaimTransfer.Status.SENT, last_error='', next_retry_at=None, sent_at=timezone.now(),
        updated_at=timezone.now(), **sent)
    transfer.refresh_from_db()
    owner = transfer.organization.owner if transfer.organization_id else None
    if owner is not None:
        from .services import _notify

        _notify(owner, 'claim_money_sent', booking_id=transfer.booking_id, amount=str(transfer.amount),
                currency=transfer.currency)
    return transfer


def retry_claim_transfer(transfer: ClaimTransfer, *, actor, reason: str) -> ClaimTransfer:
    """An admin retry from Money (after fixing the cause). Same safety as the automatic one."""
    from adminops.audit import record

    if transfer.status == ClaimTransfer.Status.SENT:
        return transfer
    before = transfer.status
    transfer = send_claim_transfer(transfer.pk)
    record(actor=actor, action='claim_transfer.retry', obj=transfer, before=before, after=transfer.status,
           reason=reason)
    return transfer


def send_due_claim_transfers() -> int:
    """Called by the payout sweep: send waiting transfers and retry failed ones (up to MAX_AUTO_ATTEMPTS)."""
    now = timezone.now()
    stale = now - timedelta(minutes=STALE_MINUTES)
    due = ClaimTransfer.objects.filter(
        Q(status=ClaimTransfer.Status.PENDING)
        | Q(status=ClaimTransfer.Status.FAILED, attempts__lt=MAX_AUTO_ATTEMPTS, next_retry_at__lte=now)
        | Q(status=ClaimTransfer.Status.PROCESSING, started_at__lt=stale)
    ).values_list('id', flat=True)
    sent = 0
    for transfer_id in list(due[:100]):
        sent += send_claim_transfer(transfer_id).status == ClaimTransfer.Status.SENT
    return sent
