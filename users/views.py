from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from organizations.models import Organization
from vrcrides.permissions import IsAdminOnly
from .models import KYCProfile
from .serializers import KYCProfileSerializer


class KYCProfileViewSet(ModelViewSet):
    """
    Admin: full CRUD over every KYC profile.
    Authenticated non-admin: may submit + read their own profile only (POST /api/kyc/, GET /api/kyc/me/).
    """
    queryset = KYCProfile.objects.select_related('user').all().order_by('-id')
    serializer_class = KYCProfileSerializer

    def get_permissions(self):
        # Submission and reading own profile are open to any authenticated user;
        # everything else (list across users, approve/deny) is admin-only.
        if self.action in {'create', 'me'}:
            return [IsAuthenticated()]
        return [IsAdminOnly()]

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated:
            return KYCProfile.objects.none()
        if user.is_superuser or user.role == User.Role.ADMIN:
            return self.queryset
        return self.queryset.filter(user=user)

    def perform_create(self, serializer):
        user = self.request.user
        if KYCProfile.objects.filter(user=user).exists():
            raise ValidationError('A KYC profile already exists for this user.')
        # Force user=request.user and status=PENDING; never let the client decide either.
        serializer.save(user=user, status=KYCProfile.Status.PENDING)

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def me(self, request):
        """Convenience: a host fetches their own KYC profile without needing the id."""
        profile = KYCProfile.objects.filter(user=request.user).first()
        if not profile:
            return Response({'detail': 'No KYC profile submitted yet.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(KYCProfileSerializer(profile).data)

    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        profile = self.get_object()
        if profile.status != KYCProfile.Status.PENDING:
            return Response(
                {'detail': f'KYC is already {profile.get_status_display()}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        profile.status = KYCProfile.Status.APPROVED
        profile.reviewed_at = timezone.now()
        profile.save(update_fields=['status', 'reviewed_at'])
        user = profile.user
        user.is_kyc_verified = True
        user.save(update_fields=['is_kyc_verified'])
        Organization.objects.filter(owner=user).update(is_verified=True)
        from notifications.services import notify
        notify(user=user, event='kyc_approved', context={})
        return Response(KYCProfileSerializer(profile).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def deny(self, request, pk=None):
        profile = self.get_object()
        if profile.status != KYCProfile.Status.PENDING:
            return Response(
                {'detail': f'KYC is already {profile.get_status_display()}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        profile.status = KYCProfile.Status.REJECTED
        profile.reviewed_at = timezone.now()
        profile.save(update_fields=['status', 'reviewed_at'])
        from notifications.services import notify
        notify(user=profile.user, event='kyc_denied', context={})
        return Response(KYCProfileSerializer(profile).data, status=status.HTTP_200_OK)
