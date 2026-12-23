"""
Checks a renter must pass before paying.

Self-drive cars: the renter's driving licence must be approved, the renter must
be at least the car's minimum age on the pickup day (car's local time zone), and
the licence must be valid through the return date. Chauffeur-only cars skip the
licence checks.

Insurance (when BOOKINGS_REQUIRE_INSURANCE is on, the default): the booking must
be covered by the owner's verified policy for the car on those dates, or the
renter must have uploaded proof of their own insurance for this booking (not
rejected). VRC Rides itself provides no coverage.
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
    if record and record.status != BookingInsurance.Status.REJECTED:
        return True
    policy = owner_policy_for(booking)
    if policy is None:
        return False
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
        return ['Your driving licence must be approved before you can pay for a self-drive car.']
    tz = ZoneInfo(vehicle.timezone or 'UTC')
    pickup_day = booking.start_at.astimezone(tz).date()
    return_day = booking.end_at.astimezone(tz).date()
    blockers = []
    if licence.age_on(pickup_day) < vehicle.min_renter_age:
        blockers.append(f'You must be at least {vehicle.min_renter_age} on the pickup day to drive this car.')
    if licence.expiry_date < return_day:
        blockers.append('Your driving licence must be valid through the return date.')
    return blockers


def renter_blockers(booking) -> list[str]:
    blockers = licence_blockers(booking)
    if settings.BOOKINGS_REQUIRE_INSURANCE and not insurance_satisfied(booking):
        blockers.append(
            'Insurance is required for this booking: upload proof of your own insurance on the booking page.'
        )
    return blockers


def requirements(booking) -> dict:
    """What the renter still needs to do before paying (for the checkout screen)."""
    from users.models import DriverLicense

    licence = DriverLicense.objects.filter(user=booking.user).first()
    return {
        'licence_required': booking.vehicle.drive_mode == 'self_drive',
        'licence_status': licence.status if licence else None,
        'insurance_required': bool(settings.BOOKINGS_REQUIRE_INSURANCE),
        'insurance_ok': insurance_satisfied(booking) if settings.BOOKINGS_REQUIRE_INSURANCE else True,
        'blockers': renter_blockers(booking),
    }
