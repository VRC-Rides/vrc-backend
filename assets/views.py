from datetime import datetime, time, timedelta

from django.db.models import Max, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from bookings.models import Booking
from organizations.models import OrganizationMember
from .permissions import VehiclePublicReadWritePermission
from .models import Package, Vehicle, VehicleImage
from .serializers import PackageSerializer, VehicleImageSerializer, VehiclePublicSerializer, VehicleSerializer
from vrcrides.permissions import IsAdminOrPublicReadOnly


class VehicleViewSet(ModelViewSet):
    queryset = Vehicle.objects.select_related('organization').prefetch_related('images').all().order_by('-id')
    permission_classes = [VehiclePublicReadWritePermission]

    def get_serializer_class(self):
        if self.action in {'list', 'retrieve'}:
            return VehiclePublicSerializer
        return VehicleSerializer

    def get_queryset(self):
        queryset = Vehicle.objects.select_related('organization').prefetch_related('images').all().order_by('-id')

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

    @action(detail=True, methods=['post'], parser_classes=[FormParser, MultiPartParser])
    def add_image(self, request, pk=None):
        vehicle = self.get_object()
        self.check_object_permissions(request, vehicle)
        file = request.FILES.get('image') or request.data.get('image')
        if not file:
            raise ValidationError('No image file provided. Use form field "image".')

        # Reject anything that isn't an image. Limit to ~5MB by default; override via env.
        import os as _os
        allowed_types = {'image/jpeg', 'image/png', 'image/webp', 'image/avif'}
        content_type = getattr(file, 'content_type', '') or ''
        if content_type not in allowed_types:
            raise ValidationError(
                f'Unsupported image type "{content_type or "unknown"}". '
                f'Allowed: {", ".join(sorted(allowed_types))}.'
            )

        max_bytes = int(_os.getenv('VEHICLE_IMAGE_MAX_BYTES', str(5 * 1024 * 1024)))
        size = getattr(file, 'size', None)
        if size is not None and size > max_bytes:
            raise ValidationError(
                f'Image is too large ({size} bytes). Maximum allowed is {max_bytes} bytes.'
            )

        # Cap per-vehicle image count to avoid abuse / runaway storage.
        max_images = int(_os.getenv('VEHICLE_IMAGE_MAX_COUNT', '20'))
        if vehicle.images.count() >= max_images:
            raise ValidationError(f'A vehicle can have at most {max_images} images.')

        next_pos = (vehicle.images.aggregate(m=Max('position'))['m'] or 0) + 1
        vi = VehicleImage.objects.create(vehicle=vehicle, image=file, position=next_pos)
        return Response(
            VehicleImageSerializer(vi, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=['post'], url_path='images/(?P<image_id>[0-9]+)/remove')
    def remove_image(self, request, pk=None, image_id=None):
        vehicle = self.get_object()
        self.check_object_permissions(request, vehicle)
        img = VehicleImage.objects.filter(vehicle=vehicle, id=image_id).first()
        if not img:
            raise ValidationError('Image not found.')
        img.delete()
        return Response({}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='available_slots')
    def available_slots(self, request, pk=None):
        """Return suggested date ranges when the vehicle is free. Public read."""
        vehicle = self.get_object()
        if not vehicle.is_active:
            return Response([])
        after = request.query_params.get('after', '').strip()
        slot_days = max(1, min(14, int(request.query_params.get('slot_days', 3) or 3)))
        limit = max(1, min(20, int(request.query_params.get('limit', 5) or 5)))
        if after:
            try:
                from datetime import date
                after_date = parse_date(after)
            except (TypeError, ValueError):
                after_date = timezone.now().date()
        else:
            after_date = timezone.now().date()
        from datetime import date as date_type
        start_dt = timezone.make_aware(datetime.combine(after_date, time.min))
        end_search = start_dt + timedelta(days=90)
        busy = (
            Booking.objects.filter(
                vehicle=vehicle,
                status__in=[Booking.Status.CREATED, Booking.Status.CONFIRMED],
                start_at__lt=end_search,
                end_at__gt=start_dt,
            )
            .values_list('start_at', 'end_at')
            .order_by('start_at')
        )
        busy_ranges = [(s, e) for s, e in busy]
        slots = []
        cursor = start_dt
        while len(slots) < limit and cursor < end_search:
            slot_end = cursor + timedelta(days=slot_days)
            overlap = any(cursor < e and slot_end > s for s, e in busy_ranges)
            if not overlap:
                slots.append({
                    'start_date': cursor.date().isoformat(),
                    'end_date': (slot_end - timedelta(days=1)).date().isoformat(),
                })
                cursor = slot_end
            else:
                for s, e in busy_ranges:
                    if cursor < e and slot_end > s:
                        cursor = e
                        break
                else:
                    cursor = slot_end
        return Response(slots)


class PackageViewSet(ModelViewSet):
    queryset = Package.objects.all().order_by('-id')
    serializer_class = PackageSerializer
    permission_classes = [IsAdminOrPublicReadOnly]
