"""Follow-ups for pickup, return and damage claims: reminders, then an admin alert. Each is sent once."""

from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from bookings.models import Booking

from .models import DamageClaim, TripCheck, TripFollowUp

S = Booking.Status


def _once(booking: Booking, key: str) -> bool:
    """True the first time this follow-up is claimed for the booking (safe with several workers)."""
    try:
        with transaction.atomic():
            TripFollowUp.objects.create(booking=booking, key=key)
        return True
    except IntegrityError:
        return False


def _notify(user, event: str, booking: Booking, **context) -> None:
    from notifications.services import notify

    if user is not None:
        notify(user=user, event=event, context={'booking_id': booking.id, 'vehicle_name': booking.vehicle.name,
                                                **context})


def _owner(booking: Booking):
    org = booking.vehicle.organization
    return org.owner if org and org.owner_id else None


def _alert(subject: str, body: str, booking: Booking) -> None:
    from payments.services import alert_admins

    alert_admins(subject, body, booking_id=booking.id)


def _step(booking: Booking, kind: str, planned, now, stats: dict) -> None:
    """One side recorded (remind the other after PICKUP_REMINDER_MINUTES, alert admins after
    PICKUP_ADMIN_ALERT_MINUTES), or nobody did by the planned time (remind both, then alert admins)."""
    word = 'pickup' if kind == TripCheck.Kind.CHECK_IN else 'return'
    event = 'pickup_reminder' if kind == TripCheck.Kind.CHECK_IN else 'return_reminder'
    checks = list(booking.checks.filter(kind=kind))
    remind = timedelta(minutes=settings.PICKUP_REMINDER_MINUTES)
    alert = timedelta(minutes=settings.PICKUP_ADMIN_ALERT_MINUTES)
    if len(checks) == 1:
        first = checks[0]
        waiting = _owner(booking) if first.party == TripCheck.Party.RENTER else booking.user
        waiting_role = 'owner' if first.party == TripCheck.Party.RENTER else 'renter'
        if now - first.created_at >= remind and _once(booking, f'{word}-reminder'):
            _notify(waiting, event, booking, by=first.party)
            stats['reminders'] += 1
        if now - first.created_at >= alert and _once(booking, f'{word}-admin'):
            _alert(f'The {waiting_role} has not confirmed the {word}',
                   f'Booking {booking.id}: the {first.party} recorded the {word} '
                   f'{int((now - first.created_at).total_seconds() // 60)} minutes ago; the {waiting_role} has not '
                   'confirmed it after two messages. Contact them.', booking)
            stats['alerts'] += 1
    elif not checks and planned is not None:
        if now - planned >= remind and _once(booking, f'{word}-late'):
            _notify(booking.user, event, booking, by='')
            _notify(_owner(booking), event, booking, by='')
            stats['reminders'] += 1
        if now - planned >= alert and _once(booking, f'{word}-late-admin'):
            _alert(f'No {word} recorded', f'Booking {booking.id}: the planned {word} time passed '
                   f'{int((now - planned).total_seconds() // 60)} minutes ago and neither side recorded it.', booking)
            stats['alerts'] += 1


@shared_task
def trip_follow_ups(now=None) -> dict:
    now = now or timezone.now()
    stats = {'reminders': 0, 'alerts': 0, 'claim_reminders': 0, 'claims_due': 0}
    for booking in Booking.objects.filter(status=S.CONFIRMED, start_at__lte=now + timedelta(
            hours=settings.PICKUP_CHECK_OPEN_HOURS)).select_related('vehicle__organization__owner', 'user'):
        _step(booking, TripCheck.Kind.CHECK_IN, booking.start_at, now, stats)
    for booking in Booking.objects.filter(status=S.IN_PROGRESS).select_related(
            'vehicle__organization__owner', 'user'):
        _step(booking, TripCheck.Kind.CHECK_OUT, booking.end_at, now, stats)

    claims = DamageClaim.objects.filter(status=DamageClaim.Status.OPEN, renter_answered_at__isnull=True)
    for claim in claims.filter(reminder_sent_at__isnull=True,
                               created_at__lte=now - timedelta(hours=settings.CLAIM_REMINDER_HOURS)):
        if DamageClaim.objects.filter(pk=claim.pk, reminder_sent_at__isnull=True).update(reminder_sent_at=now):
            _notify(claim.booking.user, 'damage_claim_reminder', claim.booking,
                    claim_amount=str(claim.amount_requested), currency=claim.booking.currency,
                    answer_due=claim.answer_due_at.isoformat() if claim.answer_due_at else '')
            stats['claim_reminders'] += 1
    for claim in claims.filter(answer_due_at__lte=now).select_related('booking'):
        if _once(claim.booking, f'claim-{claim.id}-due'):
            _alert('Damage claim ready to decide',
                   f'Booking {claim.booking_id}: the renter did not answer the damage claim within '
                   f'{settings.CLAIM_ANSWER_HOURS} hours. You can decide it now.', claim.booking)
            stats['claims_due'] += 1
    return stats
