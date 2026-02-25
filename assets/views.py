from rest_framework.viewsets import ModelViewSet

from vrcrides.permissions import IsAdminOrReadOnly
from .models import Package, Vehicle
from .serializers import PackageSerializer, VehicleSerializer


class VehicleViewSet(ModelViewSet):
    queryset = Vehicle.objects.all().order_by('-id')
    serializer_class = VehicleSerializer
    permission_classes = [IsAdminOrReadOnly]


class PackageViewSet(ModelViewSet):
    queryset = Package.objects.all().order_by('-id')
    serializer_class = PackageSerializer
    permission_classes = [IsAdminOrReadOnly]
