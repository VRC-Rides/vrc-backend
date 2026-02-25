from rest_framework.permissions import BasePermission

from .models import User


class IsAdminOrSelfForUserViewSet(BasePermission):
    """Restrict user management: admin full access, users only themselves."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser or user.role == User.Role.ADMIN:
            return True

        if view.action in {"retrieve", "update", "partial_update"}:
            return True
        return False

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            return True
        return obj.id == user.id
