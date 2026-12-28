"""
Checks a renter must pass before the card is charged.

Card hold (2026-12-28): the renter gives details, documents and card in one visit. `hold_blockers` are what must be
in place before the card can be HELD (license and insurance proof submitted, age and expiry fine on the dates given);
`renter_blockers` are what must be APPROVED before the held card is charged. A refusal releases the hold.

Self-drive cars: the renter's driving licence must be approved, the renter must
be at least the car's minimum age on the pickup day (car's local time zone), and
the licence must be valid through the return date. Chauffeur-only cars skip the
licence checks.

Insurance (when BOOKINGS_REQUIRE_INSURANCE is on, the default): the booking must
be covered by the owner's verified policy for the car on those dates, or the
renter's own insurance proof for this booking must be VERIFIED by an admin.
Proof waiting for review does not count for the charge, but it is enough to
hold the card. VRC Rides itself provides no coverage.
"""

from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Q


def owner_policy_for(booking):
    from insurance.models import InsurancePolicy

    vehicle = booking.vehicle
    tz = ZoneInfo(vehicle.timezone or 'UTC')
    start = booking.start_at.astimezone(tz).date()
    end = booking.end_at.astimezone(tz).date()
    return (
        InsurancePolicy.objects.filter(
            Q(vehicle=vehicle) | Q(vehicle__isnull=True, organization_id=vehicle.organization_id),
            status=InsurancePolicy.Status.VERIFIED,
            is_active=True,
            active_from__lte=start,
            active_to__gte=end,
        )
        .order_by('vehicle_id')
        .first()
    )


def insurance_satisfied(booking) -> bool:
    from insurance.models import BookingInsurance

    record = BookingInsurance.objects.filter(booking=booking).first()
    if record and record.status == BookingInsurance.Status.VERIFIED:
        return True
    policy = owner_policy_for(booking)
    if policy is None:
        return False
    if record and record.status == BookingInsurance.Status.SUBMITTED:
        return True  # the owner's policy covers it; keep the renter's proof as submitted
    BookingInsurance.objects.update_or_create(
        booking=booking,
        defaults={'source': BookingInsurance.Source.OWNER_POLICY, 'policy': policy,
                  'provider_name': policy.provider_name, 'status': BookingInsurance.Status.VERIFIED},
    )
    return True


def licence_blockers(booking) -> list[str]:
    from users.models import DriverLicense

    vehicle = booking.vehicle
    if vehicle.drive_mode != 'self_drive':
        return []
    licence = DriverLicense.objects.filter(user=booking.user).first()
    if licence is None or licence.status != DriverLicense.Status.APPROVED:
        return ["Your driver's license must be approved before you can pay for a self-drive car."]
    tz = ZoneInfo(vehicle.timezone or 'UTC')
    pickup_day = booking.start_at.astimezone(tz).date()
    return_day = booking.end_at.astimezone(tz).date()
    blockers = []
    if licence.age_on(pickup_day) < vehicle.min_renter_age:
        blockers.append(f'You must be at least {vehicle.min_renter_age} on the pickup day to drive this car.')
    if licence.expiry_date < return_day:
        blockers.append("Your driver's license must be valid through the return date.")
    return blockers


def renter_blockers(booking) -> list[str]:
    blockers = licence_blockers(booking)
    if settings.BOOKINGS_REQUIRE_INSURANCE and not insurance_satisfied(booking):
        status = insurance_status(booking)
        if status == 'submitted':
            blockers.append('Your insurance proof is waiting for review.')
        elif status == 'rejected':
            blockers.append('Your insurance proof was not accepted. Upload a valid proof on the booking page.')
        else:
            blockers.append(
                'Insurance is required for this booking: upload proof of your own insurance on the booking page.'
            )
    return blockers


def insurance_status(booking) -> str | None:
    """submitted / verified / rejected for the booking's insurance record, else None."""
    from insurance.models import BookingInsurance

    return BookingInsurance.objects.filter(booking=booking).values_list('status', flat=True).first()


def requirements(booking) -> dict:
    """What the renter still needs to do (checkout screen): `blockers` stop the card hold; `approval_blockers`
    are what must be approved before the held card is charged."""
    from users.models import DriverLicense

    licence = DriverLicense.objects.filter(user=booking.user).first()
    return {
        'licence_required': booking.vehicle.drive_mode == 'self_drive',
        'licence_status': licence.status if licence else None,
        'insurance_required': bool(settings.BOOKINGS_REQUIRE_INSURANCE),
        'insurance_ok': insurance_satisfied(booking) if settings.BOOKINGS_REQUIRE_INSURANCE else True,
        'insurance_status': insurance_status(booking),
        'blockers': hold_blockers(booking),
        'approval_blockers': renter_blockers(booking),
        'awaiting': awaiting(booking) if booking.status == 'held' else [],
    }


def _licence_dates_blockers(booking, licence) -> list[str]:
    vehicle = booking.vehicle
    tz = ZoneInfo(vehicle.timezone or 'UTC')
    blockers = []
    if licence.age_on(booking.start_at.astimezone(tz).date()) < vehicle.min_renter_age:
        blockers.append(f'You must be at least {vehicle.min_renter_age} on the pickup day to drive this car.')
    if licence.expiry_date < booking.end_at.astimezone(tz).date():
        blockers.append("Your driver's license must be valid through the return date.")
    return blockers


def hold_blockers(booking) -> list[str]:
    """What stops the card from being held now. Everything here can be done in the same visit."""
    from insurance.models import BookingInsurance
    from users.models import DriverLicense

    blockers = []
    if booking.vehicle.drive_mode == 'self_drive':
        licence = DriverLicense.objects.filter(user=booking.user).first()
        if licence is None:
            blockers.append("Add your driver's license to book this self-drive car.")
        elif licence.status == DriverLicense.Status.REJECTED:
            blockers.append("Your driver's license was not approved. Upload a new one to book.")
        else:
            blockers.extend(_licence_dates_blockers(booking, licence))
    if settings.BOOKINGS_REQUIRE_INSURANCE and not insurance_satisfied(booking):
        status = insurance_status(booking)
        if status == BookingInsurance.Status.REJECTED:
            blockers.append('Your insurance proof was not accepted. Upload a valid proof to book.')
        elif status != BookingInsurance.Status.SUBMITTED:
            blockers.append("The owner's insurance does not cover these dates: add proof of your own insurance.")
    return blockers


def awaiting(booking) -> list[str]:
    """What a held booking still waits for before the card is charged: owner, license, insurance."""
    from users.models import DriverLicense

    waits = []
    if booking.owner_approved_at is None:
        waits.append('owner')
    if booking.vehicle.drive_mode == 'self_drive':
        licence = DriverLicense.objects.filter(user=booking.user).first()
        if (licence is None or licence.status != DriverLicense.Status.APPROVED
                or _licence_dates_blockers(booking, licence)):
            waits.append('license')
    if settings.BOOKINGS_REQUIRE_INSURANCE and not insurance_satisfied(booking):
        waits.append('insurance')
    return waits
