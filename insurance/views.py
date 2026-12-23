from django.db import transaction
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ModelViewSet

from vrcrides.access import is_admin, org_ids_for, personal_organization_for
from vrcrides.permissions import IsAdminOnly
from vrcrides.storage import private_file_response

from .models import BookingInsurance, Claim, InsurancePolicy
from .serializers import BookingInsuranceSerializer, ClaimSerializer, InsurancePolicySerializer


def _reason(request, required: bool) -> str:
    reason = str(request.data.get('reason', '') or '').strip()[:2000]
    if required and not reason:
        raise ValidationError({'reason': 'Give a reason so it can be fixed and resubmitted.'})
    return reason


class InsurancePolicyViewSet(ModelViewSet):
    """Owners manage their own policies (whole garage, or one car); admins verify them.
    Editing a verified policy sends it back for review."""

    serializer_class = InsurancePolicySerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        queryset = InsurancePolicy.objects.order_by('-id')
        user = self.request.user
        if is_admin(user) and self.request.query_params.get('scope') == 'all':
            status_filter = self.request.query_params.get('status')
            return queryset.filter(status=status_filter) if status_filter else queryset
        if is_admin(user) and self.action not in ('list', 'create'):
            return queryset
        return queryset.filter(organization_id__in=org_ids_for(user))

    def _check_vehicle(self, serializer, org_id):
        vehicle = serializer.validated_data.get('vehicle')
        if vehicle is not None and vehicle.organization_id != org_id:
            raise ValidationError({'vehicle': 'Choose one of your own cars.'})

    def perform_create(self, serializer):
        vehicle = serializer.validated_data.get('vehicle')
        org_id = vehicle.organization_id if vehicle else personal_organization_for(self.request.user).id
        if org_id not in org_ids_for(self.request.user):
            raise ValidationError({'vehicle': 'Choose one of your own cars.'})
        serializer.save(organization_id=org_id, status=InsurancePolicy.Status.PENDING)

    def perform_update(self, serializer):
        self._check_vehicle(serializer, serializer.instance.organization_id)
        doc = serializer.validated_data.get('document')
        if doc and serializer.instance.document:
            serializer.instance.document.delete(save=False)
        serializer.save(status=InsurancePolicy.Status.PENDING, rejection_reason='')

    def _decide(self, request, pk, verified: bool):
        if not is_admin(request.user):
            raise PermissionDenied()
        reason = _reason(request, required=not verified)
        with transaction.atomic():
            policy = InsurancePolicy.objects.select_for_update().get(pk=pk)
            policy.status = InsurancePolicy.Status.VERIFIED if verified else InsurancePolicy.Status.REJECTED
            policy.rejection_reason = '' if verified else reason
            policy.save(update_fields=['status', 'rejection_reason'])
        return Response(self.get_serializer(policy).data)

    @action(detail=True, methods=['post'])
    def verify(self, request, pk=None):
        return self._decide(request, pk, True)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, pk, False)

    @action(detail=True, methods=['get'])
    def document(self, request, pk=None):
        return private_file_response(self.get_object().document)


class BookingInsuranceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Per-booking insurance records. The renter uploads proof via
    POST /api/bookings/{id}/insurance/; admins verify or reject here."""

    serializer_class = BookingInsuranceSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from django.db.models import Q

        user = self.request.user
        queryset = BookingInsurance.objects.select_related('booking', 'booking__vehicle').order_by('-id')
        if is_admin(user):
            status_filter = self.request.query_params.get('status')
            return queryset.filter(status=status_filter) if status_filter else queryset
        return queryset.filter(Q(booking__user=user) | Q(booking__vehicle__organization_id__in=org_ids_for(user)))

    def _decide(self, request, pk, verified: bool):
        if not is_admin(request.user):
            raise PermissionDenied()
        reason = _reason(request, required=not verified)
        from datetime import timedelta

        from django.conf import settings
        from django.utils import timezone

        from bookings.models import Booking
        from notifications.services import notify

        window = settings.BOOKING_PAYMENT_WINDOW_MINUTES
        with transaction.atomic():
            record = BookingInsurance.objects.select_for_update().get(pk=pk)
            record.status = BookingInsurance.Status.VERIFIED if verified else BookingInsurance.Status.REJECTED
            record.rejection_reason = '' if verified else reason
            record.save(update_fields=['status', 'rejection_reason'])
            # The payment window was paused during review: restart it now, so the
            # renter has the full window to pay (or to upload a new proof).
            booking = Booking.objects.select_for_update(of=('self',)).get(pk=record.booking_id)
            if booking.status in (Booking.Status.AWAITING_PAYMENT, Booking.Status.CREATED):
                restart = timezone.now() + timedelta(minutes=window)
                if booking.expires_at is None or booking.expires_at < restart:
                    booking.expires_at = restart
                    booking.save(update_fields=['expires_at', 'updated_at'])
        notify(user=booking.user, event='insurance_verified' if verified else 'insurance_rejected',
               context={'booking_id': record.booking_id, 'reason': reason, 'window_minutes': window})
        return Response(self.get_serializer(record).data)

    @action(detail=True, methods=['post'])
    def verify(self, request, pk=None):
        return self._decide(request, pk, True)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        return self._decide(request, pk, False)

    @action(detail=True, methods=['get'])
    def document(self, request, pk=None):
        return private_file_response(self.get_object().proof_document)


def submit_renter_proof(booking, user, data) -> tuple[dict, int]:
    """Renter's own insurance for one booking (used by the booking `insurance` action)."""
    if booking.user_id != user.id:
        raise PermissionDenied('Only the renter can add insurance proof.')
    if booking.status not in ('requested', 'awaiting_payment', 'confirmed'):
        raise ValidationError('Insurance proof can be added before the trip starts.')
    serializer = BookingInsuranceSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    if not serializer.validated_data.get('proof_document'):
        raise ValidationError({'proof_document': 'Upload your insurance card or policy document.'})
    if not serializer.validated_data.get('provider_name'):
        raise ValidationError({'provider_name': 'Enter your insurer.'})
    with transaction.atomic():
        existing = BookingInsurance.objects.select_for_update().filter(booking=booking).first()
        if existing and existing.status == BookingInsurance.Status.VERIFIED and existing.source == 'owner_policy':
            return BookingInsuranceSerializer(existing).data, status.HTTP_200_OK
        if existing:
            if existing.proof_document:
                existing.proof_document.delete(save=False)
            existing.delete()
        record = serializer.save(booking=booking, source=BookingInsurance.Source.RENTER_PROOF,
                                 status=BookingInsurance.Status.SUBMITTED, submitted_by=user)
    from notifications.services import alert_admins

    alert_admins(
        subject='Insurance proof to review',
        body=f'Booking #{booking.id}: the renter uploaded insurance proof ({record.provider_name}). '
             'The booking is held until it is verified or rejected in Admin > Approvals.',
        metadata={'booking_id': booking.id, 'booking_insurance_id': record.id},
    )
    return BookingInsuranceSerializer(record).data, status.HTTP_201_CREATED


class ClaimViewSet(ModelViewSet):
    queryset = Claim.objects.select_related('booking', 'policy').all().order_by('-id')
    serializer_class = ClaimSerializer
    permission_classes = [IsAdminOnly]

