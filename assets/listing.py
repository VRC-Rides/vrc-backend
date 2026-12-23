"""
Listing gate (server-enforced). A car is public and bookable only when:
  1. the owner is approved (organization verified after identity + ownership review),
  2. payouts are enabled on the owner's Stripe Connect account,
  3. it has a daily rate,
  4. it has at least one photo,
  5. the owner has it switched on (is_active) and it is not under offer or sold.
`listing_issues()` explains what is missing (shown to owners as a checklist).
"""

from django.db.models import Exists, OuterRef, Q

from .models import Vehicle, VehicleImage

CHECKS = [
    ('owner_approved', 'Get your identity and ownership documents approved'),
    ('payouts_enabled', 'Set up payouts with Stripe'),
    ('daily_rate', 'Set a daily rate'),
    ('photo', 'Add at least one photo'),
    ('active', 'Turn the listing on'),
    ('not_under_offer', 'Car is under offer or sold'),
]


def _sale_blocked_vehicle_ids():
    try:
        from marketplace.models import SaleListing
    except Exception:  # noqa: BLE001 - marketplace app not migrated yet
        return []
    return SaleListing.objects.filter(
        vehicle__isnull=False, status__in=[SaleListing.Status.UNDER_OFFER, SaleListing.Status.SOLD]
    ).values('vehicle_id')


def listing_checklist(vehicle: Vehicle) -> list[dict]:
    org = vehicle.organization
    settings_obj = getattr(org, 'payment_settings', None) if org else None
    state = {
        'owner_approved': bool(org and org.is_verified),
        'payouts_enabled': bool(settings_obj and settings_obj.payouts_ready),
        'daily_rate': bool(vehicle.daily_rate and vehicle.daily_rate > 0),
        'photo': vehicle.images.exists() if vehicle.pk else False,
        'active': bool(vehicle.is_active),
        'not_under_offer': not (vehicle.pk and Vehicle.objects.filter(pk=vehicle.pk, pk__in=_sale_blocked_vehicle_ids()).exists()),
    }
    return [{'code': code, 'label': label, 'done': state[code]} for code, label in CHECKS]


def listing_issues(vehicle: Vehicle) -> list[str]:
    return [item['label'] for item in listing_checklist(vehicle) if not item['done']]


def is_bookable(vehicle: Vehicle) -> bool:
    return not listing_issues(vehicle)


def publicly_listed(queryset=None):
    queryset = queryset if queryset is not None else Vehicle.objects.all()
    return queryset.filter(
        Q(is_active=True)
        & Q(daily_rate__gt=0)
        & Q(organization__is_verified=True)
        & Q(organization__payment_settings__stripe_payouts_enabled=True)
        & Q(organization__payment_settings__stripe_details_submitted=True)
        & ~Q(organization__payment_settings__stripe_account_id='')
    ).filter(
        Exists(VehicleImage.objects.filter(vehicle=OuterRef('pk')))
    ).exclude(pk__in=_sale_blocked_vehicle_ids())
