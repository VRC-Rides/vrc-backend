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


def _owner_of(booking: Booking):
    org = booking.vehicle.organization
    return org.owner if org and org.owner_id else None


def _other(booking: Booking, role: str):
    return booking.user if role == 'owner' else _owner_of(booking)


def deposit_ready(booking: Booking) -> bool:
    """True when no deposit is needed or the hold is in place at the bank."""
    if not booking.deposit_amount or booking.deposit_amount <= 0:
        return True
    deposit = Deposit.objects.filter(booking=booking).first()
    return deposit is not None and deposit.status == Deposit.Status.AUTHORIZED


def pickup_opens_at(booking: Booking):
    return booking.start_at - timedelta(hours=settings.PICKUP_CHECK_OPEN_HOURS)


def readings_differ(a: TripCheck, b: TripCheck) -> bool:
    return (abs(a.odometer - b.odometer) > settings.ODOMETER_TOLERANCE
            or abs(a.fuel_level - b.fuel_level) > settings.FUEL_TOLERANCE_PERCENT)


def pickup_reading(booking: Booking) -> int | None:
    values = list(booking.checks.filter(kind=TripCheck.Kind.CHECK_IN).values_list('odometer', flat=True))
    return max(values) if values else None


def step_state(booking: Booking, kind: str) -> dict:
    """Where pickup (check_in) or return (check_out) stands: who recorded, whether the readings differ and who still
    has to accept that, and what is still missing before the trip starts or ends."""
    checks = {c.party: c for c in booking.checks.filter(kind=kind)}
    renter, owner = checks.get(TripCheck.Party.RENTER), checks.get(TripCheck.Party.OWNER)
    differ = bool(renter and owner and readings_differ(renter, owner))
    missing = []
    if renter is None:
        missing.append('renter')
    if owner is None:
        missing.append('owner')
    if differ:
        missing += [f'{c.party}_accepts_difference' for c in (renter, owner) if not c.difference_accepted_at]
    if kind == TripCheck.Kind.CHECK_IN and not deposit_ready(booking):
        missing.append('deposit')
    return {'renter': renter, 'owner': owner, 'differ': differ, 'missing': missing}


def _photo_counts(photos, photo_kinds) -> tuple[int, int]:
    kinds = list(photo_kinds or [])
    kinds += [TripPhoto.Kind.CAR] * (len(list(photos)) - len(kinds))
    return kinds.count(TripPhoto.Kind.CAR), kinds.count(TripPhoto.Kind.ODOMETER)


def record_check(*, booking: Booking, user, kind: str, odometer: int | None = None, fuel_level: int | None = None,
                 notes: str = '', photos=(), photo_kinds=(), confirm: bool = False,
                 early_return_ok: bool = False) -> TripCheck:
    """One side records pickup or return (with photos of the car and the odometer), or confirms the other side's
    record. The trip starts only when both sides have done so, readings that differ are accepted by both, and the
    deposit hold is in place; it ends only when both have recorded the return."""
    role = role_for(user, booking)
    if role not in ('renter', 'owner'):
        raise BookingError('Only the renter or the owner can record pickup or return.')
    now = timezone.now()
    photos = list(photos)
    if kind == TripCheck.Kind.CHECK_IN:
        if booking.status != S.CONFIRMED:
            raise BookingError('Pickup can be recorded once the booking is confirmed and before the trip starts.')
        if now < pickup_opens_at(booking):
            raise BookingError(f'Pickup can be recorded from {settings.PICKUP_CHECK_OPEN_HOURS:g} hours before the '
                               'pickup time.')
    else:
        if booking.status != S.IN_PROGRESS:
            raise BookingError('The return can be recorded while the trip is under way.')
    other = booking.checks.filter(kind=kind).exclude(party=role).first()
    if confirm:
        if other is None:
            raise BookingError('There is no record from the other side to confirm yet. Record it yourself, with '
                               'photos.')
        odometer, fuel_level = other.odometer, other.fuel_level
    else:
        if odometer is None or fuel_level is None:
            raise BookingError('Enter the mileage reading and the fuel level.')
        cars, odometers = _photo_counts(photos, photo_kinds)
        if cars < settings.TRIP_CAR_PHOTOS_MIN or odometers < settings.TRIP_ODOMETER_PHOTOS_MIN:
            raise BookingError(f'Add at least {settings.TRIP_CAR_PHOTOS_MIN} photos of the car and '
                               f'{settings.TRIP_ODOMETER_PHOTOS_MIN} of the mileage reading.')
    if kind == TripCheck.Kind.CHECK_OUT:
        start = pickup_reading(booking)
        if start is not None and odometer < start:
            raise BookingError(f'The return reading ({odometer:,}) is lower than the pickup reading ({start:,}). '
                               'Check the number, or correct the pickup reading if it was wrong.')
        early = booking.end_at - now > timedelta(minutes=settings.EARLY_RETURN_MINUTES)
        if early and not early_return_ok:
            raise BookingError('early_return: The car is being returned before the planned return time. Confirm the '
                               'early return to continue. The price does not change.')
    kinds = list(photo_kinds or []) + [TripPhoto.Kind.CAR] * max(0, len(photos) - len(photo_kinds or []))
    try:
        with transaction.atomic():
            check = TripCheck.objects.create(
                booking=booking, kind=kind, party=role, recorded_by=user, odometer=odometer,
                fuel_level=fuel_level, notes=(notes or '')[:4000], confirms_other=confirm,
            )
            for photo, photo_kind in list(zip(photos, kinds))[:20]:
                TripPhoto.objects.create(check_record=check, image=photo, kind=photo_kind)
    except IntegrityError as exc:
        raise BookingError('You already recorded this.') from exc
    _advance(booking, kind, actor=user, role=role)
    booking.refresh_from_db()
    still = step_state(booking, kind)['missing']
    counterpart = _other(booking, role)
    if counterpart is not None and ('owner' if role == 'renter' else 'renter') in still:
        # Tell the other side at once; the follow-up sweep reminds them again and then alerts admins.
        _notify(counterpart, 'check_in_done' if kind == TripCheck.Kind.CHECK_IN else 'return_done',
                booking_id=booking.id, vehicle_name=booking.vehicle.name, by=role, mileage=odometer)
    return check


def _advance(booking: Booking, kind: str, *, actor=None, role: str = 'system') -> Booking:
    """Start the trip when pickup is complete, or end it when the return is complete."""
    with transaction.atomic():
        # Locked, so two records (or a record and the deposit hold) at the same moment advance it once.
        booking = Booking.objects.select_for_update().get(pk=booking.pk)
        state = step_state(booking, kind)
        if state['missing']:
            return booking
        try:
            if kind == TripCheck.Kind.CHECK_IN and booking.status == S.CONFIRMED:
                return transition(booking.id, S.IN_PROGRESS, actor=actor, actor_role=role,
                                  reason='pickup recorded by both sides')
            if kind == TripCheck.Kind.CHECK_OUT and booking.status == S.IN_PROGRESS:
                return mark_completed(booking, actor=actor, actor_role=role)
        except BookingError:
            booking.refresh_from_db()
            reached = S.IN_PROGRESS if kind == TripCheck.Kind.CHECK_IN else S.COMPLETED
            if booking.status != reached:
                raise
    return booking


def start_trip_if_ready(booking: Booking) -> Booking:
    """Called when the deposit hold is placed: the trip may now start if both sides recorded pickup."""
    return _advance(booking, TripCheck.Kind.CHECK_IN)


def accept_difference(*, booking: Booking, user, kind: str) -> TripCheck:
    role = role_for(user, booking)
    check = booking.checks.filter(kind=kind, party=role).first() if role in ('renter', 'owner') else None
    if check is None:
        raise BookingError('Record your own reading first.')
    state = step_state(booking, kind)
    if not state['differ']:
        raise BookingError('The two readings match; there is nothing to accept.')
    TripCheck.objects.filter(pk=check.pk).update(difference_accepted_at=timezone.now())
    _advance(booking, kind, actor=user, role=role)
    check.refresh_from_db()
    return check


def correct_reading(*, check: TripCheck, user, odometer: int, note: str) -> TripCheck:
    """Correct a mistyped odometer reading. The original stays on record; both sides accept the result again."""
    booking = check.booking
    role = role_for(user, booking)
    if not (role == check.party or role == 'admin'):
        raise BookingError('You can correct only your own reading.')
    if not (note or '').strip():
        raise BookingError('Say why the reading is corrected.')
    if booking.status not in (S.CONFIRMED, S.IN_PROGRESS) and role != 'admin':
        raise BookingError('Readings can no longer be changed for this trip.')
    odometer = int(odometer)
    if check.kind == TripCheck.Kind.CHECK_OUT:
        start = pickup_reading(booking)
        if start is not None and odometer < start:
            raise BookingError(f'The return reading ({odometer:,}) is lower than the pickup reading ({start:,}).')
    else:
        returned = list(booking.checks.filter(kind=TripCheck.Kind.CHECK_OUT).values_list('odometer', flat=True))
        if returned and odometer > min(returned):
            raise BookingError(f'The pickup reading ({odometer:,}) is higher than the return reading '
                               f'({min(returned):,}).')
    with transaction.atomic():
        check = TripCheck.objects.select_for_update().get(pk=check.pk)
        if check.original_odometer is None:
            check.original_odometer = check.odometer
        check.odometer = odometer
        check.correction_note = note.strip()[:500]
        check.corrected_by = user
        check.corrected_at = timezone.now()
        check.save()
        TripCheck.objects.filter(booking=booking, kind=check.kind).update(difference_accepted_at=None)
    _advance(booking, check.kind, actor=user, role=role or 'admin')
    check.refresh_from_db()
    return check


def _return_time(booking: Booking):
    owner_out = booking.checks.filter(kind=TripCheck.Kind.CHECK_OUT, party=TripCheck.Party.OWNER).first()
    if owner_out:
        return owner_out.created_at
    return booking.completed_at or booking.end_at


def claim_window_ends(booking: Booking):
    return _return_time(booking) + timedelta(hours=settings.DAMAGE_CLAIM_WINDOW_HOURS)


def deposit_takeable(booking: Booking) -> Decimal:
    """The most that can be taken through VRC Rides: the deposit hold, when it is in place."""
    deposit = Deposit.objects.filter(booking=booking).first()
    if deposit is None or deposit.status != Deposit.Status.AUTHORIZED:
        return Decimal('0')
    return deposit.amount


def open_damage_claim(*, booking: Booking, user, description: str, amount: Decimal, photos=()) -> DamageClaim:
    if role_for(user, booking) != 'owner':
        raise BookingError('Only the owner can open a damage claim.')
    if booking.status != S.COMPLETED:
        raise BookingError('A damage claim can be opened after the return is recorded.')
    if timezone.now() > claim_window_ends(booking):
        raise BookingError(f'Damage claims must be opened within {settings.DAMAGE_CLAIM_WINDOW_HOURS} hours of the '
                           'return.')
    if not (description or '').strip():
        raise BookingError('Describe the damage.')
    amount = Decimal(amount)
    if amount <= 0:
        raise BookingError('Enter the amount you are claiming.')
    photos = list(photos)
    if not photos:
        raise BookingError('Add at least one photo of the damage.')
    with transaction.atomic():
        Booking.objects.select_for_update().get(pk=booking.pk)  # one open claim per booking, even when sent twice
        if DamageClaim.objects.filter(booking=booking, status=DamageClaim.Status.OPEN).exists():
            raise BookingError('A damage claim is already open for this booking.')
        if DamageClaim.objects.filter(booking=booking).exists():
            # One claim per trip: after a decision only VRC Rides can reopen it (with a reason, in History).
            raise BookingError('The damage claim for this trip was already decided. Write to us if something '
                               'new came up.')
        claim = DamageClaim.objects.create(
            booking=booking, opened_by=user, description=description.strip()[:4000], amount_requested=amount,
            answer_due_at=timezone.now() + timedelta(hours=settings.CLAIM_ANSWER_HOURS))
        for photo in photos[:20]:
            DamageClaimPhoto.objects.create(claim=claim, image=photo, by=DamageClaimPhoto.By.OWNER)
        # An existing hold (suspended owner, admin hold, dispute) is kept as it is: only its own release frees it.
        Payment.objects.filter(booking=booking, payout_hold=False, payout_status__in=[
            Payment.PayoutStatus.PENDING, Payment.PayoutStatus.FAILED]).update(
            payout_hold=True, payout_hold_reason='Damage claim open', updated_at=timezone.now())
    from notifications.emails import money_text
    from payments.services import alert_admins

    takeable = deposit_takeable(booking)
    _notify(booking.user, 'damage_claim_opened', booking_id=booking.id, claim_amount=str(amount),
            currency=booking.currency, description=description[:300], takeable=str(min(amount, takeable)),
            answer_due=claim.answer_due_at.isoformat())
    if takeable > 0:
        limit = (f'up to {money_text(booking.currency, min(amount, takeable))} can be taken from the deposit. The '
                 f'renter has {settings.CLAIM_ANSWER_HOURS} hours to answer. The deposit release and the payout wait.')
    else:
        limit = (f'No deposit is held, so nothing can be taken through VRC Rides. The renter has '
                 f'{settings.CLAIM_ANSWER_HOURS} hours to answer. The payout waits.')
    alert_admins('Damage claim opened',
                 f'The owner opened a damage claim of {money_text(booking.currency, amount)}; {limit}',
                 booking_id=booking.id, claim_id=claim.id)
    return claim


def answer_damage_claim(*, claim: DamageClaim, user, text: str, photos=()) -> DamageClaim:
    booking = claim.booking
    if role_for(user, booking) != 'renter':
        raise BookingError('Only the renter can answer this claim.')
    if not (text or '').strip():
        raise BookingError('Write your answer.')
    with transaction.atomic():
        claim = DamageClaim.objects.select_for_update().get(pk=claim.pk)
        if claim.status != DamageClaim.Status.OPEN:
            raise BookingError('This claim was already decided.')
        first = claim.renter_answered_at is None
        claim.renter_answer = text.strip()[:4000]
        claim.renter_answered_at = timezone.now()
        claim.save(update_fields=['renter_answer', 'renter_answered_at'])
        for photo in list(photos)[:20]:
            DamageClaimPhoto.objects.create(claim=claim, image=photo, by=DamageClaimPhoto.By.RENTER)
    if first:
        from payments.services import alert_admins

        _notify(claim.opened_by, 'damage_claim_answered', booking_id=booking.id,
                claim_amount=str(claim.amount_requested), currency=booking.currency)
        alert_admins('Damage claim answered', 'The renter answered the damage claim. It is ready for a decision.',
                     booking_id=booking.id, claim_id=claim.id)
    return claim


def can_decide(claim: DamageClaim, now=None) -> bool:
    now = now or timezone.now()
    return claim.renter_answered_at is not None or (claim.answer_due_at is not None and now >= claim.answer_due_at)


OUTCOMES = ('full', 'part', 'reject')


def claim_outcome(claim: DamageClaim, outcome: str, amount: Decimal | None = None) -> dict:
    """What a decision means in money: what the renter pays from the deposit and what the owner receives."""
    if outcome not in OUTCOMES:
        raise BookingError('Choose approve in full, approve in part or reject.')
    takeable = deposit_takeable(claim.booking)
    ceiling = min(claim.amount_requested, takeable)
    if outcome != 'reject' and ceiling <= 0:
        raise BookingError('No deposit is held on the card, so nothing can be taken through VRC Rides. Reject the '
                           'claim with a reason that points the owner to other options.')
    if outcome == 'reject':
        take = Decimal('0')
    elif outcome == 'full':
        take = ceiling
    else:
        take = Decimal(amount or 0)
        if take <= 0 or take >= claim.amount_requested:
            raise BookingError('For a part approval, enter an amount above zero and below the amount asked.')
        if take > ceiling:
            raise BookingError(f'Only up to {ceiling} can be taken: the deposit held on the card.')
    if outcome != 'reject' and take <= 0:
        raise BookingError('No deposit is held on the card, so nothing can be taken through VRC Rides. Reject the '
                           'claim with a reason that points the owner to other options.')
    status = (DamageClaim.Status.REJECTED if outcome == 'reject'
              else DamageClaim.Status.APPROVED if take == claim.amount_requested
              else DamageClaim.Status.PARTLY_APPROVED)
    return {'status': status, 'renter_pays': take, 'owner_receives': take,
            'deposit_released': max(takeable - take, Decimal('0')), 'deposit_held': takeable,
            'amount_requested': claim.amount_requested}


def decide_damage_claim(*, claim: DamageClaim, admin, outcome: str, amount: Decimal | None = None,
                        reason: str = '') -> DamageClaim:
    from payments.services import PaymentError, capture_deposit

    if not (reason or '').strip():
        raise BookingError('Give the reason for the decision. Both sides see it.')
    with transaction.atomic():
        claim = DamageClaim.objects.select_for_update().get(pk=claim.pk)
        if claim.status != DamageClaim.Status.OPEN:
            raise BookingError('This claim was already decided.')
        if not can_decide(claim):
            raise BookingError('Wait for the renter to answer or for the answer time to pass.')
        result = claim_outcome(claim, outcome, amount)
        take = result['renter_pays']
        if take > 0:
            deposit = Deposit.objects.select_for_update().filter(booking=claim.booking).first()
            try:
                capture_deposit(deposit, amount=take, approved_by=admin)
            except PaymentError as exc:
                raise BookingError(str(exc)) from exc
        before = claim.status
        claim.status = result['status']
        claim.capture_amount = take
        claim.decision_note = reason.strip()[:4000]
        claim.decided_by = admin
        claim.decided_at = timezone.now()
        claim.save()
        Payment.objects.filter(booking=claim.booking, payout_hold_reason='Damage claim open').update(
            payout_hold=False, payout_hold_reason='', updated_at=timezone.now())
        _audit(admin, 'damage_claim.decide', claim, before=before, after=claim.status, reason=claim.decision_note,
               extra={'amount_requested': str(claim.amount_requested), 'taken': str(take)})
        if take > 0:
            # The money taken from the deposit goes to the owner automatically, once only (claim_transfers.py).
            from payments.claim_transfers import start_claim_transfer

            start_claim_transfer(claim)
    booking = claim.booking
    ctx = dict(booking_id=booking.id, claim_amount=str(claim.amount_requested), currency=booking.currency,
               decision=claim.status, capture_amount=str(claim.capture_amount), note=claim.decision_note,
               deposit_all_taken=_whole_deposit_taken(claim))
    _notify(claim.opened_by, 'damage_claim_decided_owner', **ctx)
    _notify(booking.user, 'damage_claim_decided_renter', **ctx)
    # A released deposit that no longer waits for a claim can go now.
    from payments.services import release_deposit

    deposit = Deposit.objects.filter(booking=booking, status=Deposit.Status.AUTHORIZED).first()
    if deposit and deposit.release_after and deposit.release_after <= timezone.now():
        release_deposit(deposit)
    return claim


def reopen_damage_claim(*, claim: DamageClaim, admin, reason: str) -> DamageClaim:
    """Admin only: open a decided claim again for a new decision. Recorded in History with the reason."""
    if not (reason or '').strip():
        raise BookingError('Give the reason for reopening. It is kept in the history.')
    with transaction.atomic():
        claim = DamageClaim.objects.select_for_update().get(pk=claim.pk)
        if claim.status == DamageClaim.Status.OPEN:
            raise BookingError('This claim is already open.')
        if claim.capture_amount > 0:
            raise BookingError('Money was already taken from the deposit for this claim, and a deposit can be '
                               'taken only once. Reopening cannot change that.')
        before = claim.status
        claim.status = DamageClaim.Status.OPEN
        claim.decided_by, claim.decided_at = None, None
        claim.save(update_fields=['status', 'decided_by', 'decided_at'])
        Payment.objects.filter(booking=claim.booking, payout_hold=False, payout_status__in=[
            Payment.PayoutStatus.PENDING, Payment.PayoutStatus.FAILED]).update(
            payout_hold=True, payout_hold_reason='Damage claim open', updated_at=timezone.now())
        _audit(admin, 'damage_claim.reopen', claim, before=before, after=claim.status, reason=reason.strip())
    return claim


def _audit(actor, action: str, obj, *, before='', after='', reason='', extra=None) -> None:
    from adminops.audit import record

    record(actor=actor, action=action, obj=obj, before=before, after=after, reason=reason, extra=extra or {})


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


def _whole_deposit_taken(claim) -> bool:
    """True when the claim took the full deposit hold, so nothing of it is released."""
    deposit = Deposit.objects.filter(booking=claim.booking).first()
    return bool(deposit and claim.capture_amount > 0 and claim.capture_amount >= deposit.amount)
