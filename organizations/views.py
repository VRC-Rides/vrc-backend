from rest_framework.permissions import IsAuthenticated
from rest_framework.viewsets import ReadOnlyModelViewSet

from accounts.models import User
from organizations.models import OrganizationMember
from .models import Organization
from .serializers import OrganizationSerializer


class OrganizationViewSet(ReadOnlyModelViewSet):
    """List/retrieve organizations. Admins see all; host staff see only orgs they belong to."""

    queryset = Organization.objects.none()
    serializer_class = OrganizationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            return Organization.objects.select_related("owner").all().order_by("name")
        if user.role == User.Role.HOST_STAFF:
            org_ids = OrganizationMember.objects.filter(user=user).values_list("organization_id", flat=True)
            return Organization.objects.filter(id__in=org_ids).select_related("owner").order_by("name")
        return self.queryset
