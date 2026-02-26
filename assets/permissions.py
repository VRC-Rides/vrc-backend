from rest_framework.permissions import BasePermission, SAFE_METHODS

from accounts.models import User
from organizations.models import OrganizationMember


class VehiclePublicReadWritePermission(BasePermission):
    """
    Vehicles are publicly readable, but writes are limited to admins/superusers
    and host staff with organization membership.
    """

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return True

        user = request.user
        return bool(
            user
            and user.is_authenticated
            and (
                user.is_superuser
                or user.role in {User.Role.ADMIN, User.Role.HOST_STAFF}
            )
        )

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True

        user = request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            return True

        if user.role == User.Role.HOST_STAFF and obj.organization_id:
            return OrganizationMember.objects.filter(
                user=user,
                organization_id=obj.organization_id,
            ).exists()

        return False
