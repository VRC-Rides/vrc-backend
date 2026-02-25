from rest_framework.viewsets import ModelViewSet

from vrcrides.permissions import IsAdminOnly
from .models import KYCProfile
from .serializers import KYCProfileSerializer


class KYCProfileViewSet(ModelViewSet):
    queryset = KYCProfile.objects.select_related('user').all().order_by('-id')
    serializer_class = KYCProfileSerializer
    permission_classes = [IsAdminOnly]
