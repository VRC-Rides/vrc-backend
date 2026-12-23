"""
Access helpers for the one-account model.

There are no customer/host roles: any signed-in member can rent, buy and list.
"Owner" access to a car or sale listing comes only from membership of the
organization that owns it. Only `admin` is a role.
"""

from organizations.models import Organization, OrganizationMember


def is_admin(user) -> bool:
    return bool(user and user.is_authenticated and (user.is_superuser or getattr(user, 'role', '') == 'admin'))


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
