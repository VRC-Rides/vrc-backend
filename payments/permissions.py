from rest_framework.permissions import BasePermission, SAFE_METHODS

from accounts.models import User


class IsPaymentAdminOrScoped(BasePermission):
    """
    Object-level payment access:
    - admin/superuser: all payments
    - customer: own payments
    - host_staff: payments for organizations they belong to
    """

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.method in SAFE_METHODS:
            return True
        if view.action in {"create", "refund"}:
            return True
        user = request.user
        return bool(user.is_superuser or user.role == User.Role.ADMIN)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            return True
        if user.role == User.Role.CUSTOMER:
            return obj.customer_id == user.id
        if user.role == User.Role.HOST_STAFF:
            if obj.organization_id is None:
                return False
            return obj.organization.members.filter(user=user).exists()
        return False


class CanCreatePayment(BasePermission):
    """Customers/admins can create booking payments; host staff cannot."""

    def has_permission(self, request, view):
        if request.method not in SAFE_METHODS and view.action == "create":
            user = request.user
            if not user or not user.is_authenticated:
                return False
            if user.is_superuser:
                return True
            return user.role in {User.Role.ADMIN, User.Role.CUSTOMER}
        return True
