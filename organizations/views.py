from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from vrcrides.access import can_manage_org, is_admin, org_ids_for, personal_organization_for

from .models import Organization
from .serializers import OrganizationSerializer


class OrganizationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, GenericViewSet):
    """Organizations the user belongs to (admins: all). `POST /organizations/personal/`
    returns the user's personal organization, creating it on first use."""

    serializer_class = OrganizationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Organization.objects.select_related("owner").order_by("name")
        if is_admin(user):
            return queryset
        return queryset.filter(id__in=org_ids_for(user))

    def perform_update(self, serializer):
        if not can_manage_org(self.request.user, serializer.instance):
            raise PermissionDenied()
        serializer.save()

    @action(detail=False, methods=["post"])
    def personal(self, request):
        org = personal_organization_for(request.user)
        return Response(OrganizationSerializer(org).data, status=status.HTTP_200_OK)
