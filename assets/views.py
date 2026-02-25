from rest_framework.viewsets import ModelViewSet

from .models import Package, Vehicle
from .serializers import PackageSerializer, VehicleSerializer


class VehicleViewSet(ModelViewSet):
    queryset = Vehicle.objects.all().order_by('-id')
    serializer_class = VehicleSerializer


class PackageViewSet(ModelViewSet):
    queryset = Package.objects.all().order_by('-id')
    serializer_class = PackageSerializer
