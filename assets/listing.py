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

from vrcrides.demo import hide_demo

from .models import Vehicle, VehicleImage

# (code, label, todo): the label is a statement that is true when the item is ticked; the todo says
# what the owner needs to do (or why the car is held back) while it is not.
CHECKS = [
    ('owner_approved', 'Identity and ownership approved', 'Get your identity and ownership documents approved'),
    ('payouts_enabled', 'Payouts set up', 'Set up payouts with Stripe'),
    ('daily_rate', 'Daily rate set', 'Set a daily rate'),
    ('photo', 'At least one photo added', 'Add at least one photo'),
    ('active', 'Listing switched on', 'Turn the listing on'),
    ('not_under_offer', 'Not under offer or sold',
     'This car is under offer or sold, so it can\'t be rented. Rentals restart if the offer falls through.'),
    ('not_hidden', 'Shown on VRC Rides',
     'VRC Rides has hidden this car. See the reason on the car page or write to vrcrides@gmail.com.'),
]


def _sale_blocked_vehicle_ids():
    from marketplace.models import SaleListing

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
        'not_hidden': not vehicle.hidden_at and not bool(org and org.owner_id and org.owner.suspended_at),
    }
    return [{'code': code, 'label': label, 'todo': todo, 'done': state[code]} for code, label, todo in CHECKS]


def is_draft(vehicle: Vehicle) -> bool:
    """Never published: switched off and the owner has not pressed Publish yet."""
    return not vehicle.is_active and vehicle.published_at is None


def owner_checklist(vehicle: Vehicle) -> list[dict]:
    """What the owner sees: a draft has no "switched on" item, because that is the Publish button."""
    items = listing_checklist(vehicle)
    return [i for i in items if i['code'] != 'active'] if is_draft(vehicle) else items


def can_publish(vehicle: Vehicle) -> bool:
    return is_draft(vehicle) and all(i['done'] for i in owner_checklist(vehicle))


def listing_issues(vehicle: Vehicle) -> list[str]:
    return [item['todo'] for item in listing_checklist(vehicle) if not item['done']]


def is_bookable(vehicle: Vehicle) -> bool:
    return not listing_issues(vehicle)


def publicly_listed(queryset=None):
    queryset = queryset if queryset is not None else Vehicle.objects.all()
    return hide_demo(queryset).filter(
        Q(is_active=True)
        & Q(daily_rate__gt=0)
        & Q(organization__is_verified=True)
        & Q(organization__payment_settings__stripe_payouts_enabled=True)
        & Q(organization__payment_settings__stripe_details_submitted=True)
        & Q(organization__payment_settings__stripe_transfers_active=True)
        & ~Q(organization__payment_settings__stripe_account_id='')
    ).filter(
        Exists(VehicleImage.objects.filter(vehicle=OuterRef('pk')))
    ).filter(hidden_at__isnull=True, organization__owner__suspended_at__isnull=True
             ).exclude(pk__in=_sale_blocked_vehicle_ids())
