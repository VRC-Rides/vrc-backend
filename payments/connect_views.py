"""HTTP layer for host payout-account onboarding (see connect.py for the service)."""

from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet

from django.conf import settings
from django.http import Http404

from organizations.models import Organization
from vrcrides.access import can_manage_org, is_admin, org_ids_for

from .connect import (
    set_razorpay_account_id,
    start_stripe_connect_onboarding,
)
from .models import OrganizationPaymentSettings
from .serializers import (
    OrganizationPaymentSettingsSerializer,
    RazorpayAccountSerializer,
    StripeConnectStartSerializer,
)


def _user_can_manage_org(user, organization: Organization) -> bool:
    return can_manage_org(user, organization)


class OrganizationPayoutViewSet(ReadOnlyModelViewSet):
    """
    Per-organization payout settings. Hosts use this to:
      * see their current Stripe Connect / Razorpay state
      * kick off Stripe Connect onboarding
      * register their Razorpay fund_account_id

    Object id == Organization id (we always operate on the OneToOne).
    """

    queryset = OrganizationPaymentSettings.objects.none()
    serializer_class = OrganizationPaymentSettingsSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = "organization_id"

    def get_queryset(self):
        user = self.request.user
        queryset = OrganizationPaymentSettings.objects.select_related("organization")
        if is_admin(user):
            return queryset.all()
        return queryset.filter(organization_id__in=org_ids_for(user))

    def _resolve_org(self, organization_id) -> Organization:
        org = get_object_or_404(Organization, pk=organization_id)
        if not _user_can_manage_org(self.request.user, org):
            raise PermissionDenied("You can't manage payouts for this organization.")
        return org

    def retrieve(self, request, *args, **kwargs):
        org = self._resolve_org(kwargs.get(self.lookup_field))
        settings_obj, _ = OrganizationPaymentSettings.objects.get_or_create(organization=org)
        return Response(OrganizationPaymentSettingsSerializer(settings_obj).data)

    @action(detail=True, methods=["post"], url_path="connect_onboarding")
    def connect_onboarding(self, request, organization_id=None):
        """Create or refresh the Stripe Connect onboarding link for this org."""
        org = self._resolve_org(organization_id)
        serializer = StripeConnectStartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            payload = start_stripe_connect_onboarding(
                organization=org,
                refresh_url=serializer.validated_data["refresh_url"],
                return_url=serializer.validated_data["return_url"],
                business_email=getattr(request.user, "email", None),
            )
        except (ImproperlyConfigured, ValueError) as exc:
            raise ValidationError(str(exc)) from exc
        return Response(payload, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="razorpay_account")
    def razorpay_account(self, request, organization_id=None):
        """Set the Razorpay fund_account_id for this org (manual, host pastes it in)."""
        if not settings.RAZORPAY_ENABLED:
            raise Http404()
        org = self._resolve_org(organization_id)
        serializer = RazorpayAccountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        settings_obj = set_razorpay_account_id(
            organization=org,
            razorpay_account_id=serializer.validated_data["razorpay_account_id"],
        )
        return Response(
            OrganizationPaymentSettingsSerializer(settings_obj).data,
            status=status.HTTP_200_OK,
        )
