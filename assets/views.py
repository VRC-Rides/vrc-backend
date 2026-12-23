import os
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from bookings.models import BlockedDate, Booking
from bookings.serializers import BlockedDateSerializer
from organizations.models import Organization
from vrcrides.access import is_admin, is_org_member, org_ids_for, owns_vehicle, personal_organization_for
from vrcrides.geo import regions_payload

from .listing import publicly_listed
from .models import Package, Vehicle, VehicleImage
from .serializers import PackageSerializer, VehicleImageSerializer, VehicleOwnerSerializer, VehiclePublicSerializer

ALLOWED_IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/avif'}
SORTS = {
    'price': 'daily_rate', '-price': '-daily_rate', 'year': 'year', '-year': '-year', 'newest': '-created_at',
}


def _decimal(value):
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class VehicleViewSet(ModelViewSet):
    """Public search over listed cars; owners manage their own cars.

    Anyone signed in can list a car: if no organization is given, the user's
    personal organization is used (created on first listing)."""

    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_permissions(self):
        if self.action in {'list', 'retrieve', 'available_slots', 'calendar'}:
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_serializer_class(self):
        if self.action in {'list', 'retrieve'} and not self._is_owner_view():
            return VehiclePublicSerializer
        return VehicleOwnerSerializer

    def _is_owner_view(self):
        if self.action != 'retrieve':
            return False
        user = self.request.user
        if not user.is_authenticated:
            return False
        vehicle = Vehicle.objects.filter(pk=self.kwargs.get('pk')).first()
        return bool(vehicle and (owns_vehicle(user, vehicle) or is_admin(user)))

    def _base(self):
        return Vehicle.objects.select_related('organization', 'organization__owner').prefetch_related('images', 'addons')

    def get_queryset(self):
        user = self.request.user
        base = self._base()
        if self.action == 'list':
            return self._search(publicly_listed(base))
        if self.action == 'retrieve':
            if user.is_authenticated:
                if is_admin(user):
                    return base
                return (publicly_listed(base) | base.filter(organization_id__in=org_ids_for(user))).distinct()
            return publicly_listed(base)
        if self.action in {'available_slots', 'calendar'}:
            return base
        # Mutations: own cars only (admins: all).
        if is_admin(user):
            return base
        return base.filter(organization_id__in=org_ids_for(user))

    def _search(self, queryset):
        p = self.request.query_params
        city = ' '.join(p.get('city', '').split())
        if city:
            queryset = queryset.filter(city__iexact=city)
        for key in ('country', 'state', 'era', 'transmission', 'drive_mode', 'make'):
            value = p.get(key, '').strip()
            if value:
                queryset = queryset.filter(**{f'{key}__iexact': value})
        q = p.get('q', '').strip()
        if q:
            queryset = queryset.filter(
                Q(make__icontains=q) | Q(model__icontains=q) | Q(name__icontains=q) | Q(city__icontains=q)
            )
        if _int(p.get('year_min')):
            queryset = queryset.filter(year__gte=_int(p.get('year_min')))
        if _int(p.get('year_max')):
            queryset = queryset.filter(year__lte=_int(p.get('year_max')))
        if _decimal(p.get('price_min')) is not None:
            queryset = queryset.filter(daily_rate__gte=_decimal(p.get('price_min')))
        if _decimal(p.get('price_max')) is not None:
            queryset = queryset.filter(daily_rate__lte=_decimal(p.get('price_max')))
        if p.get('instant_book') in ('1', 'true'):
            queryset = queryset.filter(instant_book=True)

        start = parse_date((p.get('start_date') or '').strip())
        end = parse_date((p.get('end_date') or '').strip())
        if start and end and start <= end:
            start_dt = timezone.make_aware(datetime.combine(start, time.min))
            end_dt = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
            busy = Booking.objects.filter(
                status__in=Booking.HOLDING_STATUSES, start_at__lt=end_dt, end_at__gt=start_dt
            ).values('vehicle_id')
            blocked = BlockedDate.objects.filter(start_date__lte=end, end_date__gte=start).values('vehicle_id')
            queryset = queryset.exclude(pk__in=busy).exclude(pk__in=blocked)
        return queryset.order_by(SORTS.get(p.get('sort', ''), '-created_at'), '-id').distinct()

    # ---- owner actions ---------------------------------------------------
    def perform_create(self, serializer):
        user = self.request.user
        org_id = self.request.data.get('organization')
        if org_id:
            organization = get_object_or_404(Organization, pk=org_id)
            if not (is_admin(user) or is_org_member(user, organization.id)):
                raise PermissionDenied('You can only list cars for your own organization.')
        else:
            organization = personal_organization_for(user)
        serializer.save(organization=organization)

    def perform_update(self, serializer):
        vehicle = serializer.instance
        if not (is_admin(self.request.user) or owns_vehicle(self.request.user, vehicle)):
            raise PermissionDenied('You can only edit your own cars.')
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        vehicle = self.get_object()
        if not (is_admin(request.user) or owns_vehicle(request.user, vehicle)):
            raise PermissionDenied('You can only delete your own cars.')
        if vehicle.bookings.exists():
            vehicle.is_active = False
            vehicle.save(update_fields=['is_active'])
            return Response({'detail': 'This car has bookings, so it was unlisted instead of deleted.'},
                            status=status.HTTP_200_OK)
        vehicle.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['get'])
    def mine(self, request):
        queryset = self._base().filter(organization_id__in=org_ids_for(request.user)).order_by('-id')
        return Response(VehicleOwnerSerializer(queryset, many=True, context={'request': request}).data)

    def _owned(self, pk):
        vehicle = get_object_or_404(Vehicle, pk=pk)
        if not (owns_vehicle(self.request.user, vehicle) or is_admin(self.request.user)):
            raise PermissionDenied('You can only manage your own cars.')
        return vehicle

    @action(detail=True, methods=['post'], parser_classes=[FormParser, MultiPartParser])
    def add_image(self, request, pk=None):
        vehicle = self._owned(pk)
        file = request.FILES.get('image') or request.data.get('image')
        if not file:
            raise ValidationError('No image file provided. Use form field "image".')
        content_type = getattr(file, 'content_type', '') or ''
        if content_type not in ALLOWED_IMAGE_TYPES:
            raise ValidationError(
                f'Unsupported image type "{content_type or "unknown"}". '
                f'Allowed: {", ".join(sorted(ALLOWED_IMAGE_TYPES))}.'
            )
        max_bytes = int(os.getenv('VEHICLE_IMAGE_MAX_BYTES', str(5 * 1024 * 1024)))
        size = getattr(file, 'size', None)
        if size is not None and size > max_bytes:
            raise ValidationError(f'Image is too large ({size} bytes). Maximum allowed is {max_bytes} bytes.')
        max_images = int(os.getenv('VEHICLE_IMAGE_MAX_COUNT', '20'))
        if vehicle.images.count() >= max_images:
            raise ValidationError(f'A vehicle can have at most {max_images} images.')
        next_pos = (vehicle.images.aggregate(m=Max('position'))['m'] or 0) + 1
        vi = VehicleImage.objects.create(vehicle=vehicle, image=file, position=next_pos)
        return Response(VehicleImageSerializer(vi, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='images/(?P<image_id>[0-9]+)/remove')
    def remove_image(self, request, pk=None, image_id=None):
        vehicle = self._owned(pk)
        img = VehicleImage.objects.filter(vehicle=vehicle, id=image_id).first()
        if not img:
            raise ValidationError('Image not found.')
        img.image.delete(save=False)
        img.delete()
        return Response({}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post'], url_path='blocked_dates')
    def blocked_dates(self, request, pk=None):
        vehicle = self._owned(pk)
        if request.method == 'GET':
            return Response(BlockedDateSerializer(vehicle.blocked_dates.all(), many=True).data)
        serializer = BlockedDateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        block = serializer.save(vehicle=vehicle)
        return Response(BlockedDateSerializer(block).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='blocked_dates/(?P<block_id>[0-9]+)/remove')
    def remove_blocked_date(self, request, pk=None, block_id=None):
        vehicle = self._owned(pk)
        BlockedDate.objects.filter(vehicle=vehicle, pk=block_id).delete()
        return Response({}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get', 'post'])
    def addons(self, request, pk=None):
        vehicle = self._owned(pk)
        if request.method == 'GET':
            return Response(PackageSerializer(vehicle.addons.all(), many=True).data)
        serializer = PackageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        addon = serializer.save(vehicle=vehicle)
        return Response(PackageSerializer(addon).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get'])
    def calendar(self, request, pk=None):
        """Public: busy date ranges (no booking details) for the next 180 days."""
        vehicle = get_object_or_404(Vehicle, pk=pk)
        now = timezone.now()
        busy = Booking.objects.filter(
            vehicle=vehicle, status__in=Booking.HOLDING_STATUSES, end_at__gt=now,
            start_at__lt=now + timedelta(days=180),
        ).values_list('start_at', 'end_at')
        blocks = vehicle.blocked_dates.filter(end_date__gte=now.date())
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(vehicle.timezone or 'UTC')
        ranges = [
            {'start_date': s.astimezone(tz).date().isoformat(),
             'end_date': (e.astimezone(tz) - timedelta(seconds=1)).date().isoformat(), 'kind': 'booked'}
            for s, e in busy
        ] + [
            {'start_date': b.start_date.isoformat(), 'end_date': b.end_date.isoformat(), 'kind': 'blocked'}
            for b in blocks
        ]
        return Response(sorted(ranges, key=lambda r: r['start_date']))

    @action(detail=True, methods=['get'], url_path='available_slots')
    def available_slots(self, request, pk=None):
        """Suggested free date ranges (respects bookings and owner blocks). Public."""
        vehicle = get_object_or_404(publicly_listed(Vehicle.objects.all()), pk=pk)
        slot_days = max(vehicle.min_days, min(14, _int(request.query_params.get('slot_days')) or 3))
        limit = max(1, min(20, _int(request.query_params.get('limit')) or 5))
        after_date = parse_date(request.query_params.get('after', '').strip()) or timezone.now().date()
        after_date = max(after_date, timezone.now().date() + timedelta(days=1))
        start_dt = timezone.make_aware(datetime.combine(after_date, time.min))
        end_search = start_dt + timedelta(days=120)
        busy = [
            (s, e) for s, e in Booking.objects.filter(
                vehicle=vehicle, status__in=Booking.HOLDING_STATUSES, start_at__lt=end_search, end_at__gt=start_dt,
            ).values_list('start_at', 'end_at')
        ]
        for block in vehicle.blocked_dates.filter(end_date__gte=after_date):
            busy.append((
                timezone.make_aware(datetime.combine(block.start_date, time.min)),
                timezone.make_aware(datetime.combine(block.end_date + timedelta(days=1), time.min)),
            ))
        busy.sort()
        slots = []
        cursor = start_dt
        while len(slots) < limit and cursor < end_search:
            slot_end = cursor + timedelta(days=slot_days)
            clash = next(((s, e) for s, e in busy if cursor < e and slot_end > s), None)
            if clash is None:
                slots.append({
                    'start_date': cursor.date().isoformat(),
                    'end_date': slot_end.date().isoformat(),
                })
                cursor = slot_end
            else:
                cursor = timezone.make_aware(datetime.combine((clash[1] + timedelta(hours=23)).date(), time.min))
        return Response(slots)


class PackageViewSet(ModelViewSet):
    """Add-ons. Read: public for active add-ons. Write: the car's owner."""

    serializer_class = PackageSerializer

    def get_permissions(self):
        if self.action in {'list', 'retrieve'}:
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = Package.objects.select_related('vehicle').order_by('-id')
        vehicle_id = self.request.query_params.get('vehicle')
        if vehicle_id:
            queryset = queryset.filter(vehicle_id=vehicle_id)
        if self.action in {'list', 'retrieve'}:
            return queryset.filter(is_active=True)
        user = self.request.user
        if is_admin(user):
            return queryset
        return queryset.filter(vehicle__organization_id__in=org_ids_for(user))

    def perform_create(self, serializer):
        vehicle = get_object_or_404(Vehicle, pk=self.request.data.get('vehicle'))
        if not (owns_vehicle(self.request.user, vehicle) or is_admin(self.request.user)):
            raise PermissionDenied('You can only add add-ons to your own cars.')
        serializer.save(vehicle=vehicle)


class RegionsView(APIView):
    """States and provinces for the US and Canada (signup, listing and search forms)."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            'countries': [{'code': 'US', 'name': 'United States', 'currency': 'USD', 'distance_unit': 'mi'},
                          {'code': 'CA', 'name': 'Canada', 'currency': 'CAD', 'distance_unit': 'km'}],
            'regions': regions_payload(),
            'eras': [{'code': 'vintage', 'label': 'Vintage (before 1946)'},
                     {'code': 'classic', 'label': 'Classic (1946-1979)'},
                     {'code': 'retro', 'label': 'Retro (1980-2000)'},
                     {'code': 'modern', 'label': 'Modern (2001+)'}],
        })
