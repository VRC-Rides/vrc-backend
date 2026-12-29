"""
Access helpers for the one-account model.

There are no customer/host roles: any signed-in member can rent, buy and list.
"Owner" access to a car or sale listing comes only from membership of the
organization that owns it. Only `admin` is a role.
"""

from organizations.models import Organization, OrganizationMember


def is_admin(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'role', '') == 'admin'))


ADMIN_CANNOT_TRADE = ('Admin accounts cannot rent, list, buy or sell. Use a member account for that.')
SUSPENDED_TEXT = ('Your account is suspended. You can still see your trips and their messages, and write to '
                  'support at vrcrides@gmail.com.')


def is_super_admin(user) -> bool:
    return bool(user and user.is_authenticated and user.is_superuser)


def is_suspended(user) -> bool:
    return bool(user and user.is_authenticated and getattr(user, 'suspended_at', None))


def trade_refusal(user) -> str:
    """Why this person may not book, list, sell, offer or start a chat ('' when they may)."""
    if is_admin(user):
        return ADMIN_CANNOT_TRADE
    if is_suspended(user):
        return SUSPENDED_TEXT
    return ''


def ensure_can_trade(user) -> None:
    """Refuse renting, listing, buying and selling for admins and suspended people (API and site)."""
    from rest_framework.exceptions import PermissionDenied

    reason = trade_refusal(user)
    if reason:
        raise PermissionDenied(reason)


def org_ids_for(user) -> list[int]:
    if not user or not user.is_authenticated:
        return []
    return list(OrganizationMember.objects.filter(user=user).values_list('organization_id', flat=True))


def is_org_member(user, organization_id) -> bool:
    if not organization_id or not user or not user.is_authenticated:
        return False
    return OrganizationMember.objects.filter(user=user, organization_id=organization_id).exists()


def can_manage_org(user, organization) -> bool:
    if organization is None:
        return False
    return is_admin(user) or is_org_member(user, organization.id)


def owns_vehicle(user, vehicle) -> bool:
    return bool(vehicle and vehicle.organization_id and is_org_member(user, vehicle.organization_id))


def personal_organization_for(user) -> Organization:
    """Return the user's organization for "List my car", creating a personal one if needed.

    Never creates a duplicate: reuses the first organization the user owns.
    """
    org = Organization.objects.filter(owner=user).order_by('id').first()
    if org is None:
        name = f"{user.first_name} {user.last_name}".strip() or user.email.split('@')[0]
        country = user.country if user.country in ('US', 'CA') else 'US'
        # An owner whose identity was approved before they had an organization
        # starts verified (approval only marks organizations that exist then).
        org = Organization.objects.create(
            name=f"{name}'s garage", owner=user, is_personal=True, country=country,
            is_verified=bool(getattr(user, 'is_kyc_verified', False)),
        )
    OrganizationMember.objects.get_or_create(
        user=user, organization=org, defaults={'role': OrganizationMember.Role.OWNER}
    )
    return org
