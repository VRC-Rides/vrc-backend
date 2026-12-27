"""
Booking lifecycle service. `transition()` is the ONLY code that changes
Booking.status: it locks the row, validates the move, stamps timestamps and
writes a BookingEvent audit row.

    requested --accept--> awaiting_payment --payment--> confirmed --pickup--> in_progress --return--> completed
        |  \\--decline--> declined      |                    |                    |
        |   \\--24h-----> expired       \\--60 min--> expired |                    |
        \\------------ cancel ----------+--------------------+----(admin only)----/--> cancelled

Only a successful payment moves a booking to `confirmed`.
"""

import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from assets.listing import listing_issues
from assets.models import Vehicle
from vrcrides.access import is_admin, owns_vehicle

from .models import BlockedDate, Booking, BookingEvent
from .pricing import PricingError, compute_quote, snapshot_fields

logger = logging.getLogger(__name__)

S = Booking.Status

TRANSITIONS = {
    S.CREATED: {S.AWAITING_PAYMENT, S.CONFIRMED, S.CANCELLED, S.EXPIRED},
    S.REQUESTED: {S.AWAITING_PAYMENT, S.DECLINED, S.CANCELLED, S.EXPIRED},
    S.AWAITING_PAYMENT: {S.CONFIRMED, S.CANCELLED, S.EXPIRED},
    S.CONFIRMED: {S.IN_PROGRESS, S.COMPLETED, S.CANCELLED},
    S.IN_PROGRESS: {S.COMPLETED, S.CANCELLED},
    S.COMPLETED: set(),
    S.CANCELLED: set(),
    S.EXPIRED: set(),
    S.DECLINED: set(),
}

TIMESTAMP_FIELD = {
    S.AWAITING_PAYMENT: 'accepted_at',
    S.CONFIRMED: 'confirmed_at',
    S.IN_PROGRESS: 'started_at',
    S.COMPLETED: 'completed_at',
    S.CANCELLED: 'cancelled_at',
}


class BookingError(ValueError):
    """A business-rule violation, safe to show to the user."""


def transition(booking_id: int, to_status: str, *, actor=None, actor_role: str = '', reason: str = '',
               metadata: dict | None = None, **fields) -> Booking:
    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=booking_id)
        current = booking.status
        if to_status not in TRANSITIONS.get(current, set()):
            raise BookingError(f'Booking cannot move from {current} to {to_status}.')
        now = timezone.now()
        booking.status = to_status
        stamp = TIMESTAMP_FIELD.get(to_status)
        update = {'status', 'updated_at'}
        if stamp and getattr(booking, stamp) is None:
            setattr(booking, stamp, now)
            update.add(stamp)
        if to_status in (S.CONFIRMED, S.IN_PROGRESS, S.COMPLETED, S.CANCELLED, S.EXPIRED, S.DECLINED):
            booking.expires_at = None
            update.add('expires_at')
        for key, value in fields.items():
            setattr(booking, key, value)
            update.add(key)
        booking.save(update_fields=list(update))
        BookingEvent.objects.create(
            booking=booking,
            from_status=current,
            to_status=to_status,
            actor=actor if getattr(actor, 'is_authenticated', False) else None,
            actor_role=actor_role,
            reason=reason,
            metadata=metadata or {},
        )
        return booking


def local_day(vehicle, moment) -> str:
    """The calendar day of `moment` where the car is (ISO), not in UTC."""
    from zoneinfo import ZoneInfo

    return moment.astimezone(ZoneInfo(vehicle.timezone or 'UTC')).date().isoformat()


def local_pickup_text(booking) -> str:
    """"Mar 8, 2026 at 10:00 AM (MST)" in the car's own time zone."""
    from zoneinfo import ZoneInfo

    from notifications.emails import day_text

    local = booking.start_at.astimezone(ZoneInfo(booking.vehicle.timezone or 'UTC'))
    hour = local.hour % 12 or 12
    return f"{day_text(local.date())} at {hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'} ({local.tzname()})"


def _notify(user, event, booking, **extra):
    from notifications.services import notify

    notify(
        user=user,
        event=event,
        context={
            'booking_id': booking.id,
            'vehicle_name': booking.vehicle.name,
            'start_date': local_day(booking.vehicle, booking.start_at),
            'end_date': local_day(booking.vehicle, booking.end_at),
            'total_amount': str(booking.total_amount),
            'currency': booking.currency,
            **extra,
        },
    )


def _owner_users(booking):
    org = booking.vehicle.organization
    return [org.owner] if org and org.owner_id else []


def blocked_overlap(vehicle, start_at, end_at) -> bool:
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(vehicle.timezone or 'UTC')
    start_date = start_at.astimezone(tz).date()
    # The return day itself is not rented overnight; block check covers nights used.
    last_date = (end_at.astimezone(tz) - timedelta(seconds=1)).date()
    return BlockedDate.objects.filter(
        vehicle=vehicle, start_date__lte=last_date, end_date__gte=start_date
    ).exists()


def create_booking(*, user, vehicle: Vehicle, start_at, end_at, package=None, message: str = '') -> Booking:
    now = timezone.now()
    if start_at <= now:
        raise BookingError('Pickup must be in the future.')
    if end_at <= start_at:
        raise BookingError('Return must be after pickup.')

    with transaction.atomic():
        vehicle = Vehicle.objects.select_for_update(of=('self',)).select_related('organization').get(pk=vehicle.pk)
        if owns_vehicle(user, vehicle):
            raise BookingError("You can't book your own car.")
        issues = listing_issues(vehicle)
        if issues:
            raise BookingError('This car is not available for booking right now.')
        try:
            quote = compute_quote(vehicle=vehicle, start_at=start_at, end_at=end_at, package=package)
        except PricingError as exc:
            raise BookingError(str(exc)) from exc
        if quote.days < vehicle.min_days:
            raise BookingError(f'This car has a minimum of {vehicle.min_days} day(s).')
        if blocked_overlap(vehicle, start_at, end_at):
            raise BookingError('The owner has blocked some of these dates.')
        conflict = Booking.objects.filter(
            vehicle=vehicle,
            status__in=Booking.HOLDING_STATUSES,
            start_at__lt=end_at,
            end_at__gt=start_at,
        ).exists()
        if conflict:
            raise BookingError('This car is already booked for the requested dates.')

        if vehicle.instant_book:
            status = S.AWAITING_PAYMENT
            expires_at = now + timedelta(minutes=settings.BOOKING_PAYMENT_WINDOW_MINUTES)
        else:
            status = S.REQUESTED
            expires_at = now + timedelta(hours=settings.BOOKING_REQUEST_EXPIRY_HOURS)
        try:
            with transaction.atomic():
                booking = Booking.objects.create(
                    user=user,
                    vehicle=vehicle,
                    package=package,
                    start_at=start_at,
                    end_at=end_at,
                    status=status,
                    expires_at=expires_at,
                    renter_message=message[:2000],
                    **snapshot_fields(quote),
                )
        except IntegrityError as exc:
            # The exclusion constraint is the final guard against double-booking.
            raise BookingError('This car is already booked for the requested dates.') from exc
        BookingEvent.objects.create(booking=booking, from_status='', to_status=status, actor=user, actor_role='renter')

    if status == S.REQUESTED:
        _notify(user, 'booking_requested', booking)
        for owner in _owner_users(booking):
            _notify(owner, 'owner_booking_request', booking)
    else:
        _notify(user, 'booking_created', booking)
    return booking


def accept_request(booking: Booking, *, actor) -> Booking:
    if not (owns_vehicle(actor, booking.vehicle) or is_admin(actor)):
        raise BookingError('Only the owner can accept this request.')
    if booking.status != S.REQUESTED:
        raise BookingError('Only pending requests can be accepted.')
    if booking.expires_at and booking.expires_at <= timezone.now():
        raise BookingError('This request has expired.')
    booking = transition(
        booking.id, S.AWAITING_PAYMENT, actor=actor, actor_role='owner',
        expires_at=timezone.now() + timedelta(minutes=settings.BOOKING_PAYMENT_WINDOW_MINUTES),
    )
    _notify(booking.user, 'booking_accepted', booking)
    return booking


def decline_request(booking: Booking, *, actor, reason: str = '') -> Booking:
    if not (owns_vehicle(actor, booking.vehicle) or is_admin(actor)):
        raise BookingError('Only the owner can decline this request.')
    if booking.status != S.REQUESTED:
        raise BookingError('Only pending requests can be declined.')
    booking = transition(booking.id, S.DECLINED, actor=actor, actor_role='owner', reason=reason)
    _notify(booking.user, 'booking_declined', booking, reason=reason)
    return booking


def role_for(user, booking: Booking, as_role: str | None = None) -> str | None:
    roles = []
    if booking.user_id == getattr(user, 'id', None):
        roles.append('renter')
    if owns_vehicle(user, booking.vehicle):
        roles.append('owner')
    if is_admin(user):
        roles.append('admin')
    if as_role:
        return as_role if as_role in roles else None
    for preferred in ('renter', 'owner', 'admin'):
        if preferred in roles:
            return preferred
    return None


def cancellation_preview(booking: Booking, *, user, as_role: str | None = None) -> dict:
    from .policy import preview_refund

    role = role_for(user, booking, as_role)
    if role is None:
        raise BookingError('You cannot cancel this booking.')
    _check_cancellable(booking, role)
    preview = preview_refund(booking, cancelled_by=role)
    return {**preview.as_dict(), 'cancelled_by': role, 'status': booking.status}


def _check_cancellable(booking: Booking, role: str):
    if booking.status in (S.COMPLETED, S.CANCELLED, S.EXPIRED, S.DECLINED):
        raise BookingError('This booking can no longer be cancelled.')
    if booking.status == S.IN_PROGRESS and role != 'admin':
        raise BookingError('The trip has started. Contact support to end it early.')


def cancel_booking(booking: Booking, *, user, reason: str = '', as_role: str | None = None) -> Booking:
    from payments.services import cancel_pending_payments, release_deposit_for_booking, refund_for_cancellation

    from .policy import preview_refund

    from payments.models import Payment

    role = role_for(user, booking, as_role)
    if role is None:
        raise BookingError('You cannot cancel this booking.')

    raced = []
    with transaction.atomic():
        # Decide from the locked, current row, never from the caller's copy: a payment
        # may have confirmed the booking (or the trip started) since it was read.
        # mark_payment_succeeded locks this row too, so it either finished before
        # this point (we see CONFIRMED and refund under the policy) or runs after the
        # cancel (it sees CANCELLED and refunds in full as a late payment).
        booking = Booking.objects.select_for_update(of=('self',)).select_related('vehicle').get(pk=booking.pk)
        _check_cancellable(booking, role)
        paid = Payment.objects.filter(
            booking=booking, status__in=(Payment.Status.SUCCEEDED, Payment.Status.REFUNDED)
        ).exists()
        if booking.status in (S.REQUESTED, S.AWAITING_PAYMENT, S.CREATED) and not paid:
            raced = cancel_pending_payments(booking)
            booking = transition(
                booking.id, S.CANCELLED, actor=user, actor_role=role, reason=reason,
                cancelled_by=role, cancellation_reason=reason,
            )
        else:
            preview = preview_refund(booking, cancelled_by=role)
            booking = transition(
                booking.id, S.CANCELLED, actor=user, actor_role=role, reason=reason,
                cancelled_by=role, cancellation_reason=reason,
                metadata={'refund_percent': str(preview.percent), 'refund_amount': str(preview.amount)},
            )
            refund_for_cancellation(booking, amount=preview.amount, actor=user)

    # A payment that completed at Stripe while its intent was being cancelled is
    # recorded now; the booking is no longer payable, so it is refunded in full.
    from payments.services import mark_payment_succeeded

    for payment in raced:
        mark_payment_succeeded(payment=payment)
    release_deposit_for_booking(booking)

    booking.refresh_from_db()
    _notify(booking.user, 'booking_cancelled', booking, reason=reason or 'cancelled', refund_amount=str(booking.refund_amount),
            cancelled_by=role, was_paid=paid)
    for owner in _owner_users(booking):
        if owner.id != booking.user_id:
            _notify(owner, 'owner_booking_cancelled', booking, cancelled_by=role, reason=reason or 'cancelled')
    return booking


def mark_completed(booking: Booking, *, actor=None) -> Booking:
    from payments.services import schedule_payout_after_completion

    booking = transition(booking.id, S.COMPLETED, actor=actor, actor_role='system' if actor is None else 'admin')
    schedule_payout_after_completion(booking)
    return booking


ZERO = Decimal('0')
