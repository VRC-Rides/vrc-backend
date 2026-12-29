import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from bookings.models import Booking

from .models import Deposit, Payment, Refund
from .services import (
    SETTLEMENT_HOLD_REASON,
    alert_admins,
    authorize_deposit,
    place_deposit_now,
    claim_payout,
    execute_payout,
    payout_eligible_q,
    refresh_settlement,
    release_deposit,
    retry_refund,
)

logger = logging.getLogger(__name__)

MAX_PAYOUT_ATTEMPTS = 8


def _update_payout_state(payment_id: str, **fields) -> None:
    Payment.objects.filter(id=payment_id).update(updated_at=timezone.now(), **fields)


@shared_task
def process_host_payout(payment_id) -> str:
    """Pay one owner. Safe under duplicate delivery and concurrent workers:
    the claim is an atomic conditional UPDATE and the Stripe transfer uses the
    stable idempotency key `payout-<payment id>`."""
    if not claim_payout(payment_id):
        return 'skipped'
    try:
        execute_payout(payment_id)
    except Exception:  # noqa: BLE001 - recorded as FAILED; the sweep retries later
        logger.exception('Payout failed for payment %s', payment_id)
        return 'failed'
    return 'paid'


@shared_task
def release_due_payouts() -> int:
    """Send payouts that are due (24h after completion), not held, not disputed."""
    stale = timezone.now() - timedelta(minutes=30)
    due = Payment.objects.filter(payout_eligible_q()).filter(
        Q(payout_status=Payment.PayoutStatus.PENDING)
        | Q(payout_status=Payment.PayoutStatus.FAILED, payout_attempts__lt=MAX_PAYOUT_ATTEMPTS)
        | Q(payout_status=Payment.PayoutStatus.PROCESSING, payout_started_at__lt=stale)
    ).values_list('id', flat=True)
    count = 0
    for payment_id in list(due[:200]):
        if process_host_payout(payment_id) == 'paid':
            count += 1
    # Damage claim money for owners rides on the same sweep (sent once; failed ones retried).
    from .claim_transfers import send_due_claim_transfers

    try:
        send_due_claim_transfers()
    except Exception:  # noqa: BLE001 - one bad row must not stop the payout sweep
        logger.exception('Claim transfer sweep failed')
    return count


@shared_task
def manage_deposits() -> dict:
    """Place holds shortly before pickup, re-authorize long trips, release after a clean return."""
    now = timezone.now()
    stats = {'authorized': 0, 'reauthorized': 0, 'released': 0}
    active = [Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS]

    for deposit in Deposit.objects.filter(
        status=Deposit.Status.SCHEDULED, authorize_after__lte=now, booking__status__in=active, attempts__lt=5
    ).select_related('booking', 'payment'):
        if _safely(lambda d: place_deposit_now(d.pk), deposit, 'place'):
            deposit.refresh_from_db()
            stats['authorized'] += deposit.status == Deposit.Status.AUTHORIZED

    reauth_before = now - timedelta(hours=settings.DEPOSIT_REAUTH_AFTER_HOURS)
    for deposit in Deposit.objects.filter(
        status=Deposit.Status.AUTHORIZED, authorized_at__lt=reauth_before
    ).select_related('booking', 'payment'):
        booking = deposit.booking
        still_needed = booking and (
            booking.status in active or (deposit.release_after and deposit.release_after > now)
        )
        # A hold is renewed through the trip and the claim period, and while a claim is open.
        if still_needed or (booking and _claim_open(booking)):
            if _safely(authorize_deposit, deposit, 're-authorize'):
                stats['reauthorized'] += 1

    for deposit in Deposit.objects.filter(
        status__in=[Deposit.Status.AUTHORIZED, Deposit.Status.SCHEDULED], release_after__lte=now
    ).select_related('booking', 'payment'):
        if _claim_open(deposit.booking):
            continue
        release_deposit(deposit)
        stats['released'] += 1

    for deposit in Deposit.objects.filter(
        status__in=[Deposit.Status.SCHEDULED, Deposit.Status.AUTHORIZED],
        booking__status__in=[Booking.Status.CANCELLED, Booking.Status.EXPIRED, Booking.Status.DECLINED],
    ).select_related('booking', 'payment'):
        release_deposit(deposit)
        stats['released'] += 1
    return stats


def _safely(action, deposit, verb: str) -> bool:
    """Run one deposit step; an unexpected error alerts admins instead of stopping the sweep."""
    try:
        action(deposit)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.exception('Deposit %s: could not %s the hold', deposit.id, verb)
        alert_admins(f'Deposit hold error ({verb})',
                     f'Deposit {deposit.id} for booking {deposit.booking_id}: {exc}. Check it in Admin.',
                     deposit_id=deposit.id)
        return False


@shared_task
def retry_failed_refunds() -> int:
    """Retry automatic refunds that failed at Stripe, with their original key."""
    due = Refund.objects.filter(status=Refund.Status.FAILED, next_retry_at__lte=timezone.now())
    count = 0
    for refund_id in list(due.values_list('id', flat=True)):
        try:
            retry_refund(refund_id)
        except Exception:  # noqa: BLE001 - keep going; the refund stays scheduled
            logger.exception('Refund retry %s crashed', refund_id)
        count += 1
    return count


@shared_task
def recheck_settlement_holds() -> int:
    """Payouts held only because Stripe had not reported the settlement: ask again,
    so a missed charge.updated cannot hold them forever. Other holds (dispute,
    damage claim, admin) are never touched."""
    released = 0
    for payment in Payment.objects.filter(payout_hold=True, payout_hold_reason=SETTLEMENT_HOLD_REASON):
        try:
            if refresh_settlement(payment):
                released += 1
        except Exception:  # noqa: BLE001
            logger.exception('Settlement re-check failed for payment %s', payment.id)
    return released


def _claim_open(booking) -> bool:
    try:
        from trips.models import DamageClaim
    except Exception:  # noqa: BLE001
        return False
    return DamageClaim.objects.filter(booking=booking, status=DamageClaim.Status.OPEN).exists()


@shared_task
def refresh_connect_accounts() -> dict:
    """Re-read owners whose payout setup is not ready, or not checked in 24h (v2 account
    events can be missed or arrive late)."""
    from .connect import refresh_connect_accounts as refresh

    return refresh(only_due=True)
