import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from bookings.models import Booking

from .models import Deposit, Payment
from .services import (
    authorize_deposit,
    claim_payout,
    execute_payout,
    payout_eligible_q,
    release_deposit,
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
        authorize_deposit(deposit)
        stats['authorized'] += deposit.status == Deposit.Status.AUTHORIZED

    reauth_before = now - timedelta(hours=settings.DEPOSIT_REAUTH_AFTER_HOURS)
    for deposit in Deposit.objects.filter(
        status=Deposit.Status.AUTHORIZED, authorized_at__lt=reauth_before
    ).select_related('booking', 'payment'):
        booking = deposit.booking
        still_needed = booking and (
            booking.status in active or (deposit.release_after and deposit.release_after > now)
        )
        if still_needed and not _claim_open(booking):
            authorize_deposit(deposit)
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


def _claim_open(booking) -> bool:
    try:
        from trips.models import DamageClaim
    except Exception:  # noqa: BLE001
        return False
    return DamageClaim.objects.filter(booking=booking, status=DamageClaim.Status.OPEN).exists()
