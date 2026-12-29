from django.db import transaction
from django.utils import timezone
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.viewsets import GenericViewSet

from organizations.models import Organization
from vrcrides.access import is_admin
from vrcrides.storage import private_file_response

from .models import DriverLicense, KYCProfile, ReviewStatus
from .serializers import DriverLicenseSerializer, KYCProfileSerializer, ReviewDecisionSerializer


class _ReviewableViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, GenericViewSet):
    """Shared flow: submit (multipart), read own, resubmit after rejection,
    admin approve/deny with a reason, private document download."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    model = None
    kind_label = ''
    kind_key = ''  # history and document-opened records: "license" or "kyc"
    file_fields: tuple = ()
    throttle_scope = 'uploads'

    def get_throttles(self):
        if self.action in {'create', 'resubmit'}:
            return [ScopedRateThrottle()]
        return []

    def get_queryset(self):
        queryset = self.model.objects.select_related('user').order_by('-id')
        user = self.request.user
        if is_admin(user):
            status_filter = self.request.query_params.get('status')
            return queryset.filter(status=status_filter) if status_filter else queryset
        return queryset.filter(user=user)

    def perform_create(self, serializer):
        user = self.request.user
        if self.model.objects.filter(user=user).exists():
            raise ValidationError(f'You already submitted your {self.kind_label}. Use resubmit if it was rejected.')
        instance = serializer.save(user=user, status=ReviewStatus.PENDING)
        self._notify(instance, 'verification_submitted')

    @action(detail=False, methods=['get'])
    def me(self, request):
        instance = self.model.objects.filter(user=request.user).first()
        if not instance:
            return Response({'detail': f'No {self.kind_label} submitted yet.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(self.get_serializer(instance).data)

    @action(detail=False, methods=['post'])
    def resubmit(self, request):
        instance = self.model.objects.filter(user=request.user).first()
        if instance is None:
            raise ValidationError(f'Submit your {self.kind_label} first.')
        if instance.status != ReviewStatus.REJECTED:
            raise ValidationError('You can resubmit only after a rejection.')
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        for field in self.file_fields:
            if field in serializer.validated_data and getattr(instance, field):
                getattr(instance, field).delete(save=False)
        instance = serializer.save(status=ReviewStatus.PENDING, rejection_reason='', reviewed_at=None,
                                   reviewed_by=None, resubmitted_at=timezone.now(),
                                   submission_count=instance.submission_count + 1)
        self._notify(instance, 'verification_submitted')
        return Response(self.get_serializer(instance).data)

    def _decide(self, request, pk, approve: bool):
        if not is_admin(request.user):
            raise PermissionDenied()
        decision = ReviewDecisionSerializer(data=request.data)
        decision.is_valid(raise_exception=True)
        reason = decision.validated_data.get('reason', '')
        if not approve and not reason.strip():
            raise ValidationError({'reason': 'Give the member a reason so they can fix and resubmit.'})
        with transaction.atomic():
            instance = self.model.objects.select_for_update().get(pk=pk)
            if instance.status != ReviewStatus.PENDING:
                return Response({'detail': f'Already {instance.get_status_display()}.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if approve:
                unopened = self.unopened_documents(request.user, instance)
                if unopened:
                    raise ValidationError({'documents': 'Open every document before approving.',
                                           'unopened': unopened})
            before = instance.status
            instance.status = ReviewStatus.APPROVED if approve else ReviewStatus.REJECTED
            instance.rejection_reason = '' if approve else reason
            instance.reviewed_at = timezone.now()
            instance.reviewed_by = request.user
            instance.save()
            self.after_decision(instance, approve)
            from adminops.audit import record

            record(actor=request.user, action=f'{self.kind_key}.{"approve" if approve else "deny"}', obj=instance,
                   before=before, after=instance.status, reason=reason)
        self._notify(instance, 'verification_approved' if approve else 'verification_rejected', reason=reason)
        return Response(self.get_serializer(instance).data)

    def after_decision(self, instance, approve: bool):
        pass

    def unopened_documents(self, admin, instance) -> list[str]:
        from adminops.audit import unopened

        return unopened(admin, self.kind_key, instance.pk, [f for f in self.file_fields if getattr(instance, f)])

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        return self._decide(request, pk, True)

    @action(detail=True, methods=['post'])
    def deny(self, request, pk=None):
        return self._decide(request, pk, False)

    @action(detail=True, methods=['get'], url_path='document/(?P<field>[a-z_]+)')
    def document(self, request, pk=None, field=None):
        instance = self.get_object()  # queryset already limits non-admins to their own
        if field not in self.file_fields:
            raise ValidationError('Unknown document.')
        response = private_file_response(getattr(instance, field))
        if is_admin(request.user) and getattr(response, 'status_code', 200) < 400:
            from adminops.audit import mark_opened

            mark_opened(request.user, self.kind_key, instance.pk, field)
        return response

    def _notify(self, instance, event, **extra):
        from notifications.services import notify

        notify(user=instance.user, event=event, context={'kind': self.kind_label, **extra})


class KYCProfileViewSet(_ReviewableViewSet):
    """Owner verification (ID + proof of ownership)."""

    model = KYCProfile
    queryset = KYCProfile.objects.none()
    serializer_class = KYCProfileSerializer
    kind_label = 'owner verification'
    kind_key = 'kyc'
    file_fields = ('id_document', 'ownership_document')

    def after_decision(self, instance, approve: bool):
        user = instance.user
        user.is_kyc_verified = approve
        user.save(update_fields=['is_kyc_verified'])
        Organization.objects.filter(owner=user).update(is_verified=approve)


class DriverLicenseViewSet(_ReviewableViewSet):
    """Renter driving licence (needed for self-drive cars). Admins see licenses whose renter has a held card
    first, soonest deadline first (`hold_deadline`)."""

    model = DriverLicense
    queryset = DriverLicense.objects.none()
    serializer_class = DriverLicenseSerializer
    kind_label = "driver's license"
    kind_key = 'license'
    file_fields = ('front_image', 'back_image')

    def get_queryset(self):
        from django.db.models import F, Min, Q

        from bookings.models import Booking

        live = ('awaiting_payment', 'held', 'confirmed', 'requested')
        queryset = super().get_queryset().annotate(
            hold_deadline=Min('user__bookings__expires_at', filter=Q(
                user__bookings__status=Booking.Status.HELD, user__bookings__vehicle__drive_mode='self_drive')),
            next_pickup=Min('user__bookings__start_at', filter=Q(user__bookings__status__in=live)))
        if is_admin(self.request.user):
            queryset = queryset.order_by(F('hold_deadline').asc(nulls_last=True), F('next_pickup').asc(nulls_last=True),
                                         '-id')
        return queryset

    def after_decision(self, instance, approve: bool):
        from payments.services import on_license_decided

        user = instance.user
        transaction.on_commit(lambda: on_license_decided(user, approve))

    @action(detail=False, methods=['post'])
    def sample(self, request):
        """QA only: an approved sample license for the caller ("Use sample documents"). 404 on the live site."""
        from django.http import Http404

        from bookings.guest import qa_tools_on, sample_license

        if not qa_tools_on():
            raise Http404
        instance = sample_license(request.user)
        from payments.services import on_license_decided

        transaction.on_commit(lambda: on_license_decided(request.user, True))
        return Response(self.get_serializer(instance).data, status=status.HTTP_201_CREATED)
