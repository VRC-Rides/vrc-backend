"""Retention job for private trip files (off by default).

With PRIVATE_FILE_RETENTION_DAYS = N > 0, trip check-in/out photos, damage-claim photos and
renter insurance proofs are deleted N days after the trip closed (completed, cancelled,
declined or expired), unless a damage claim, insurance claim or payment dispute on the
booking is still open. Booking and payment rows are never touched.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

CLOSED_BOOKING_STATUSES = ('completed', 'cancelled', 'declined', 'expired')


def _expired_bookings(days):
    from bookings.models import Booking
    from insurance.models import Claim
    from payments.models import Dispute, Payment
    from trips.models import DamageClaim

    from accounts.deletion import CLOSED_DISPUTE_STATUSES

    cutoff = timezone.now() - timedelta(days=days)
    open_claims = DamageClaim.objects.filter(status=DamageClaim.Status.OPEN).values('booking_id')
    open_ins = Claim.objects.filter(status__in=(Claim.Status.OPEN, Claim.Status.UNDER_REVIEW)).values('booking_id')
    open_disputes = Dispute.objects.exclude(status__in=CLOSED_DISPUTE_STATUSES).values('payment__booking_id')
    disputed = Payment.objects.filter(dispute_status=Payment.DisputeStatus.OPEN).values('booking_id')
    return (Booking.objects.filter(status__in=CLOSED_BOOKING_STATUSES, end_at__lt=cutoff)
            .exclude(Q(pk__in=open_claims) | Q(pk__in=open_ins) | Q(pk__in=open_disputes) | Q(pk__in=disputed)))


def purge_expired_private_files(*, dry_run: bool = False) -> dict:
    days = int(getattr(settings, 'PRIVATE_FILE_RETENTION_DAYS', 0) or 0)
    if days <= 0:
        return {'enabled': False, 'deleted': 0}
    from insurance.models import BookingInsurance
    from trips.models import DamageClaimPhoto, TripPhoto

    bookings = _expired_bookings(days)
    trip_photos = TripPhoto.objects.filter(check_record__booking__in=bookings)
    claim_photos = DamageClaimPhoto.objects.filter(claim__booking__in=bookings)
    proofs = BookingInsurance.objects.filter(booking__in=bookings).exclude(proof_document='')
    total = trip_photos.count() + claim_photos.count() + proofs.count()
    if dry_run:
        return {'enabled': True, 'deleted': 0, 'would_delete': total, 'days': days}
    deleted = 0
    for row in list(trip_photos) + list(claim_photos):
        try:
            row.image.delete(save=False)
        except Exception:  # noqa: BLE001 - keep going; the row stays so the next run retries
            logger.exception('Retention: could not delete a stored photo')
            continue
        row.delete()
        deleted += 1
    for proof in proofs:
        try:
            proof.proof_document.delete(save=False)
        except Exception:  # noqa: BLE001
            logger.exception('Retention: could not delete an insurance proof')
            continue
        BookingInsurance.objects.filter(pk=proof.pk).update(proof_document='')
        deleted += 1
    return {'enabled': True, 'deleted': deleted, 'days': days}
