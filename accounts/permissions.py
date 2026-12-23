from rest_framework.permissions import BasePermission

from vrcrides.access import is_admin


class IsAdminOrSelfForUserViewSet(BasePermission):
    """Restrict user management: admin full access, users only themselves."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if is_admin(user):
            return True

        if view.action in {"retrieve", "update", "partial_update"}:
            return True
        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_admin(user):
            return True
        return obj.id == user.id
