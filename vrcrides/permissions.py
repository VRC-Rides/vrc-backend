from rest_framework.permissions import BasePermission, SAFE_METHODS

from accounts.models import User


class IsAdminOnly(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_superuser or user.role == User.Role.ADMIN))


class IsAdminOrReadOnly(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            return True
        return user.is_superuser or user.role == User.Role.ADMIN


class IsAdminOrHostStaffReadOnly(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in SAFE_METHODS:
            return user.is_superuser or user.role in {User.Role.ADMIN, User.Role.HOST_STAFF}
        return user.is_superuser or user.role == User.Role.ADMIN
