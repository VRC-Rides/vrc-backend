import logging

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import Booking
from .services import BookingError, mark_completed, transition

logger = logging.getLogger(__name__)


@shared_task
def expire_bookings() -> dict:
    """Free the dates of bookings that were not finished in time.

    * Card step not done within BOOKING_PAYMENT_WINDOW_MINUTES: the PaymentIntent is cancelled at Stripe FIRST; if the
      card turns out to be held (or charged) already, that is recorded instead of expiring (race handled).
    * Held card not approved by the deadline (owner, license, insurance): the hold is released, nothing is charged.
    * Old `requested` bookings (made before the card hold) the owner did not answer.
    Held bookings that are fully approved but not yet charged (a missed hook) are charged here."""
    from payments.models import Payment
    from payments.services import (
        _resume,
        cancel_pending_payments,
        capture_held_booking,
        mark_payment_succeeded,
        release_booking_hold,
    )

    now = timezone.now()
    stats = {'requests_expired': 0, 'unpaid_expired': 0, 'confirmed_by_race': 0, 'held_by_race': 0,
             'holds_expired': 0, 'captured': 0}

    for booking_id in list(
        Booking.objects.filter(status=Booking.Status.REQUESTED, expires_at__lte=now).values_list('id', flat=True)
    ):
        try:
            booking = transition(booking_id, Booking.Status.EXPIRED, actor_role='system', reason='owner did not respond')
        except BookingError:
            continue
        stats['requests_expired'] += 1
        _notify(booking, 'booking_expired')

    for booking_id in list(
        Booking.objects.filter(
            status__in=[Booking.Status.AWAITING_PAYMENT, Booking.Status.CREATED], expires_at__lte=now
        ).values_list('id', flat=True)
    ):
        booking = Booking.objects.get(pk=booking_id)
        try:
            # A card held at the bank whose webhook has not arrived yet is recorded, not dropped.
            for payment in Payment.objects.filter(booking=booking, status=Payment.Status.PENDING):
                _resume(payment)
            booking.refresh_from_db()
            if booking.status not in (Booking.Status.AWAITING_PAYMENT, Booking.Status.CREATED):
                stats['held_by_race'] += 1
                continue
            raced = cancel_pending_payments(booking)
        except Exception:  # noqa: BLE001 - e.g. intent still processing; try next sweep
            logger.exception('Could not cancel pending payment for booking %s', booking_id)
            continue
        if raced:
            for payment in raced:
                mark_payment_succeeded(payment=payment)
            stats['confirmed_by_race'] += 1
            continue
        with transaction.atomic():
            locked = Booking.objects.select_for_update().get(pk=booking_id)
            if locked.status not in (Booking.Status.AWAITING_PAYMENT, Booking.Status.CREATED):
                continue
            transition(booking_id, Booking.Status.EXPIRED, actor_role='system', reason='not paid in time')
        stats['unpaid_expired'] += 1
        _notify(booking, 'booking_expired')

    for booking_id in list(Booking.objects.filter(status=Booking.Status.HELD).values_list('id', flat=True)):
        try:
            if capture_held_booking(booking_id):
                stats['captured'] += 1
                continue
            booking = Booking.objects.get(pk=booking_id)
            if booking.status == Booking.Status.HELD and booking.expires_at and booking.expires_at <= now:
                if release_booking_hold(booking_id, to_status=Booking.Status.EXPIRED, reason='not approved in time',
                                        event='booking_hold_expired'):
                    stats['holds_expired'] += 1
                    for owner in _owners(booking):
                        _notify_user(owner, booking, 'owner_booking_expired')
        except Exception:  # noqa: BLE001 - one bad booking never stops the sweep
            logger.exception('Could not process held booking %s', booking_id)
    return stats


def _owners(booking):
    from .services import _owner_users

    return _owner_users(booking)


@shared_task
def advance_trips() -> dict:
    """confirmed -> in_progress at pickup time; in_progress -> completed after return time."""
    now = timezone.now()
    stats = {'started': 0, 'completed': 0}
    for booking_id in list(
        Booking.objects.filter(status=Booking.Status.CONFIRMED, start_at__lte=now).values_list('id', flat=True)
    ):
        try:
            transition(booking_id, Booking.Status.IN_PROGRESS, actor_role='system', reason='pickup time reached')
            stats['started'] += 1
        except BookingError:
            continue
    for booking in Booking.objects.filter(status=Booking.Status.IN_PROGRESS, end_at__lte=now):
        try:
            mark_completed(booking)
            stats['completed'] += 1
        except BookingError:
            continue
    return stats


@shared_task
def send_trip_reminders() -> int:
    """Remind renter and owner once, when a confirmed trip starts within TRIP_REMINDER_HOURS (24)."""
    from datetime import timedelta

    from django.conf import settings

    from notifications.services import notify
    from .services import _owner_users, local_pickup_text

    now = timezone.now()
    horizon = now + timedelta(hours=getattr(settings, 'TRIP_REMINDER_HOURS', 24))
    sent = 0
    due = Booking.objects.filter(status=Booking.Status.CONFIRMED, reminder_sent_at__isnull=True,
                                 start_at__gt=now, start_at__lte=horizon).select_related('vehicle__organization')
    for booking in due:
        with transaction.atomic():
            claimed = Booking.objects.filter(pk=booking.pk, reminder_sent_at__isnull=True).update(reminder_sent_at=now)
            if not claimed:
                continue  # another worker took it
            ctx = {'booking_id': booking.id, 'vehicle_name': booking.vehicle.name,
                   'start_date': local_pickup_text(booking)}
            notify(user=booking.user, event='trip_reminder', context=ctx)
            for owner in _owner_users(booking):
                notify(user=owner, event='owner_trip_reminder', context=ctx)
        sent += 1
    return sent


# Backwards-compatible name for the old beat entry.
expire_abandoned_bookings = expire_bookings


def _notify(booking, event):
    _notify_user(booking.user, booking, event)


def _notify_user(user, booking, event):
    try:
        from notifications.services import notify

        from .services import local_day

        notify(user=user, event=event, context={
            'booking_id': booking.id, 'vehicle_name': booking.vehicle.name,
            'start_date': local_day(booking.vehicle, booking.start_at), 'end_date': local_day(booking.vehicle, booking.end_at)})
    except Exception:  # noqa: BLE001
        logger.exception('notify failed for booking %s', booking.id)
