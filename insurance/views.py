from rest_framework.viewsets import ModelViewSet

from vrcrides.permissions import IsAdminOnly
from .models import Claim, InsurancePolicy
from .serializers import ClaimSerializer, InsurancePolicySerializer


class InsurancePolicyViewSet(ModelViewSet):
    queryset = InsurancePolicy.objects.all().order_by('-id')
    serializer_class = InsurancePolicySerializer
    permission_classes = [IsAdminOnly]


class ClaimViewSet(ModelViewSet):
    queryset = Claim.objects.select_related('booking', 'policy').all().order_by('-id')
    serializer_class = ClaimSerializer
    permission_classes = [IsAdminOnly]
