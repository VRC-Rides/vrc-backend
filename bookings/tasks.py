import logging
import os
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from payments.models import Payment

from .models import Booking

logger = logging.getLogger(__name__)


@shared_task
def expire_abandoned_bookings() -> int:
    """
    Cancel CREATED bookings older than BOOKING_EXPIRY_MINUTES (default 15) that
    have no successful payment, freeing the held inventory window.

    Runs on a Celery Beat schedule (see CELERY_BEAT_SCHEDULE in settings).
    Returns the number of bookings cancelled (handy for tests/logging).
    """
    minutes = int(os.getenv("BOOKING_EXPIRY_MINUTES", "15"))
    cutoff = timezone.now() - timedelta(minutes=minutes)

    # Candidate bookings: still CREATED, created before the cutoff.
    candidates = Booking.objects.filter(
        status=Booking.Status.CREATED,
        created_at__lt=cutoff,
    ).values_list("id", flat=True)

    cancelled = 0
    for booking_id in list(candidates):
        with transaction.atomic():
            booking = (
                Booking.objects.select_for_update()
                .filter(id=booking_id, status=Booking.Status.CREATED)
                .first()
            )
            if not booking:
                continue
            # Don't cancel if a payment is succeeded (race: webhook landed late) or
            # still pending (customer may be mid-3DS). Only abandon when there's
            # no in-flight or completed payment.
            has_active_payment = Payment.objects.filter(
                booking=booking,
                status__in=(Payment.Status.PENDING, Payment.Status.SUCCEEDED),
            ).exists()
            if has_active_payment:
                continue
            booking.status = Booking.Status.CANCELLED
            booking.save(update_fields=["status"])
            cancelled += 1

        # Notify outside the lock; best-effort.
        try:
            from notifications.services import notify

            notify(
                user=booking.user,
                event="booking_cancelled",
                context={"booking_id": booking.id, "reason": "expired"},
            )
        except Exception:  # noqa: BLE001
            logger.exception("Failed to notify on abandoned booking %s", booking_id)

    if cancelled:
        logger.info("expire_abandoned_bookings cancelled %s booking(s)", cancelled)
    return cancelled
