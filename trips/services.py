"""Check-in/out, damage claims and reviews."""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count
from django.utils import timezone

from bookings.models import Booking
from bookings.services import BookingError, mark_completed, role_for, transition
from payments.models import Deposit, Payment

from .models import DamageClaim, DamageClaimPhoto, Review, TripCheck, TripPhoto

S = Booking.Status


def _notify(user, event, **context):
    from notifications.services import notify

    notify(user=user, event=event, context=context)


def record_check(*, booking: Booking, user, kind: str, odometer: int, fuel_level: int, notes: str = '',
                 photos=()) -> TripCheck:
    role = role_for(user, booking)
    if role not in ('renter', 'owner'):
        raise BookingError('Only the renter or the owner can record a check.')
    if kind == TripCheck.Kind.CHECK_IN and booking.status not in (S.CONFIRMED, S.IN_PROGRESS):
        raise BookingError('Check-in is available once the booking is confirmed.')
    if kind == TripCheck.Kind.CHECK_IN and booking.start_at - timezone.now() > timedelta(hours=24):
        raise BookingError('Check-in opens 24 hours before pickup.')
    if kind == TripCheck.Kind.CHECK_OUT and booking.status not in (S.IN_PROGRESS, S.COMPLETED):
        raise BookingError('Check-out is available during or right after the trip.')
    if kind == TripCheck.Kind.CHECK_OUT and booking.status == S.COMPLETED and booking.completed_at and (
        timezone.now() - booking.completed_at > timedelta(hours=settings.DAMAGE_CLAIM_WINDOW_HOURS)
    ):
        raise BookingError('The check-out window has closed.')
    try:
        with transaction.atomic():
            check = TripCheck.objects.create(
                booking=booking, kind=kind, party=role, recorded_by=user, odometer=odometer,
                fuel_level=fuel_level, notes=notes[:4000],
            )
            for photo in list(photos)[:20]:
                TripPhoto.objects.create(check_record=check, image=photo)
    except IntegrityError as exc:
        raise BookingError('You already recorded this check.') from exc

    booking.refresh_from_db()
    if kind == TripCheck.Kind.CHECK_IN and booking.status == S.CONFIRMED:
        transition(booking.id, S.IN_PROGRESS, actor=user, actor_role=role, reason='checked in')
    elif kind == TripCheck.Kind.CHECK_OUT and role == 'owner' and booking.status == S.IN_PROGRESS:
        # The owner confirming the return completes the trip.
        mark_completed(booking, actor=user)
    # Tell the other side that the check is recorded.
    other = booking.user if role == 'owner' else (booking.vehicle.organization.owner if booking.vehicle.organization else None)
    _notify(other, 'check_in_done' if kind == TripCheck.Kind.CHECK_IN else 'return_done', booking_id=booking.id,
            vehicle_name=booking.vehicle.name, by=role, mileage=odometer)
    return check


def _return_time(booking: Booking):
    owner_out = booking.checks.filter(kind=TripCheck.Kind.CHECK_OUT, party=TripCheck.Party.OWNER).first()
    if owner_out:
        return owner_out.created_at
    return booking.completed_at or booking.end_at


def open_damage_claim(*, booking: Booking, user, description: str, amount: Decimal, photos=()) -> DamageClaim:
    if role_for(user, booking) != 'owner':
        raise BookingError('Only the owner can open a damage claim.')
    if booking.status not in (S.COMPLETED, S.IN_PROGRESS):
        raise BookingError('Damage claims can be opened after the trip.')
    if timezone.now() - _return_time(booking) > timedelta(hours=settings.DAMAGE_CLAIM_WINDOW_HOURS):
        raise BookingError('Damage claims must be opened within 48 hours of return.')
    if DamageClaim.objects.filter(booking=booking, status=DamageClaim.Status.OPEN).exists():
        raise BookingError('A damage claim is already open for this booking.')
    amount = Decimal(amount)
    if amount <= 0:
        raise BookingError('Enter the amount you are claiming.')
    with transaction.atomic():
        claim = DamageClaim.objects.create(booking=booking, opened_by=user, description=description[:4000],
                                           amount_requested=amount)
        for photo in list(photos)[:20]:
            DamageClaimPhoto.objects.create(claim=claim, image=photo)
        Payment.objects.filter(booking=booking, payout_status__in=[
            Payment.PayoutStatus.PENDING, Payment.PayoutStatus.FAILED]).update(
            payout_hold=True, payout_hold_reason='Damage claim open', updated_at=timezone.now())
    _notify(booking.user, 'damage_claim_opened', booking_id=booking.id, claim_amount=str(amount),
            currency=booking.currency, description=description[:300])
    from notifications.emails import money_text
    from payments.services import alert_admins

    alert_admins('Damage claim opened', f'The owner opened a damage claim of {money_text(booking.currency, amount)}. '
                 'The deposit release is paused until you decide.',
                 booking_id=booking.id, claim_id=claim.id)
    return claim


def decide_damage_claim(*, claim: DamageClaim, admin, approve: bool, capture_amount: Decimal = Decimal('0'),
                        note: str = '') -> DamageClaim:
    from payments.services import PaymentError, capture_deposit

    if claim.status != DamageClaim.Status.OPEN:
        raise BookingError('This claim was already decided.')
    capture_amount = Decimal(capture_amount or 0)
    with transaction.atomic():
        claim = DamageClaim.objects.select_for_update().get(pk=claim.pk)
        if approve and capture_amount > 0:
            deposit = Deposit.objects.filter(booking=claim.booking).first()
            if deposit is None or deposit.status != Deposit.Status.AUTHORIZED:
                raise BookingError('There is no authorized deposit to capture; resolve outside the platform.')
            try:
                capture_deposit(deposit, amount=capture_amount, approved_by=admin)
            except PaymentError as exc:
                raise BookingError(str(exc)) from exc
        claim.status = DamageClaim.Status.APPROVED if approve else DamageClaim.Status.REJECTED
        claim.capture_amount = capture_amount if approve else Decimal('0')
        claim.decision_note = note[:4000]
        claim.decided_by = admin
        claim.decided_at = timezone.now()
        claim.save()
        Payment.objects.filter(booking=claim.booking, payout_hold_reason='Damage claim open').update(
            payout_hold=False, payout_hold_reason='', updated_at=timezone.now())
    booking = claim.booking
    ctx = dict(booking_id=booking.id, claim_amount=str(claim.amount_requested), currency=booking.currency,
               decision='approved' if approve else 'rejected', capture_amount=str(claim.capture_amount),
               note=claim.decision_note)
    _notify(claim.opened_by, 'damage_claim_decided_owner', **ctx)
    _notify(booking.user, 'damage_claim_decided_renter', **ctx)
    return claim


def submit_review(*, booking: Booking, user, rating: int, comment: str = '') -> Review:
    if booking.status != S.COMPLETED:
        raise BookingError('Reviews open after the trip is completed.')
    if booking.completed_at and timezone.now() - booking.completed_at > timedelta(days=30):
        raise BookingError('The review window (30 days) has closed.')
    role = role_for(user, booking)
    if role == 'renter':
        direction, subject = Review.Direction.RENTER_TO_OWNER, booking.vehicle.organization.owner
    elif role == 'owner':
        direction, subject = Review.Direction.OWNER_TO_RENTER, booking.user
    else:
        raise BookingError('Only the renter and the owner can review this trip.')
    try:
        with transaction.atomic():  # savepoint: a duplicate must not break the caller's transaction
            review = Review.objects.create(booking=booking, author=user, subject=subject, direction=direction,
                                           rating=int(rating), comment=comment[:2000])
    except IntegrityError as exc:
        raise BookingError('You already reviewed this trip.') from exc
    _notify(subject, 'review_received', booking_id=booking.id, rating=review.rating)
    return review


def rating_summary(user) -> tuple[float | None, int]:
    data = Review.objects.filter(subject=user, is_hidden=False).aggregate(avg=Avg('rating'), n=Count('id'))
    avg = round(float(data['avg']), 2) if data['avg'] is not None else None
    return avg, data['n']
