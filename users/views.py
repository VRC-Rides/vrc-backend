from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from organizations.models import Organization
from vrcrides.permissions import IsAdminOnly
from .models import KYCProfile
from .serializers import KYCProfileSerializer


class KYCProfileViewSet(ModelViewSet):
    queryset = KYCProfile.objects.select_related('user').all().order_by('-id')
    serializer_class = KYCProfileSerializer
    permission_classes = [IsAdminOnly]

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
        return Response(KYCProfileSerializer(profile).data, status=status.HTTP_200_OK)
