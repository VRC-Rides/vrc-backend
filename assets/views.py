from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.exceptions import PermissionDenied
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from bookings.models import Booking
from organizations.models import OrganizationMember
from .permissions import VehiclePublicReadWritePermission
from .models import Package, Vehicle
from .serializers import PackageSerializer, VehiclePublicSerializer, VehicleSerializer
from vrcrides.permissions import IsAdminOrPublicReadOnly


class VehicleViewSet(ModelViewSet):
    queryset = Vehicle.objects.select_related('organization').all().order_by('-id')
    permission_classes = [VehiclePublicReadWritePermission]

    def get_serializer_class(self):
        if self.action in {'list', 'retrieve'}:
            return VehiclePublicSerializer
        return VehicleSerializer

    def get_queryset(self):
        queryset = Vehicle.objects.select_related('organization').all().order_by('-id')

        city = self.request.query_params.get('city', '').strip()
        if city:
            normalized_city = ' '.join(city.split())
            queryset = queryset.filter(city__iexact=normalized_city)

        start_date = self.request.query_params.get('start_date')
        end_date = self.request.query_params.get('end_date')
        if start_date and end_date:
            start = parse_date(start_date.strip())
            end = parse_date(end_date.strip())
            if start and end and start <= end:
                start_dt = timezone.make_aware(datetime.combine(start, time.min))
                # End is inclusive in API params; convert to an exclusive bound.
                end_dt = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
                queryset = queryset.exclude(
                    bookings__status__in=[Booking.Status.CREATED, Booking.Status.CONFIRMED],
                    bookings__start_at__lt=end_dt,
                    bookings__end_at__gt=start_dt,
                )

        user = self.request.user
        if not user or not user.is_authenticated:
            return queryset.filter(is_active=True).distinct()

        if user.is_superuser or user.role == User.Role.ADMIN:
            return queryset.distinct()

        if user.role == User.Role.HOST_STAFF:
            org_ids = OrganizationMember.objects.filter(user=user).values_list('organization_id', flat=True)
            return queryset.filter(Q(is_active=True) | Q(organization_id__in=org_ids)).distinct()

        return queryset.filter(is_active=True).distinct()

    def perform_create(self, serializer):
        user = self.request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            serializer.save()
            return

        if user.role != User.Role.HOST_STAFF:
            raise PermissionDenied('You are not allowed to create vehicles.')

        organization = serializer.validated_data.get('organization')
        if organization is None:
            raise PermissionDenied('Host staff must provide organization.')

        is_member = OrganizationMember.objects.filter(
            user=user,
            organization=organization,
        ).exists()
        if not is_member:
            raise PermissionDenied('You can only create vehicles for your organization.')

        serializer.save()

    def perform_update(self, serializer):
        user = self.request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            serializer.save()
            return

        if user.role != User.Role.HOST_STAFF:
            raise PermissionDenied('You are not allowed to update vehicles.')

        organization = serializer.validated_data.get('organization', serializer.instance.organization)
        if organization is None:
            raise PermissionDenied('Host staff must provide organization.')

        is_member = OrganizationMember.objects.filter(
            user=user,
            organization=organization,
        ).exists()
        if not is_member:
            raise PermissionDenied('You can only update vehicles for your organization.')

        serializer.save()


class PackageViewSet(ModelViewSet):
    queryset = Package.objects.all().order_by('-id')
    serializer_class = PackageSerializer
    permission_classes = [IsAdminOrPublicReadOnly]
