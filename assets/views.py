from accounts.verification import require_verified_email
import os
from datetime import datetime, time, timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Max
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
from .listing import is_draft, owner_checklist
from bookings.serializers import BlockedDateSerializer
from organizations.models import Organization
from vrcrides.access import ensure_can_trade, is_admin, is_org_member, org_ids_for, owns_vehicle, personal_organization_for
from vrcrides.geo import ERAS, regions_payload
from vrcrides.imaging import build_versions, delete_versions
from vrcrides.pagination import ResultsPagination
from vrcrides.storage import validate_image_upload, clean_photo, PUBLIC_PHOTO_MAX_SIDE

from .listing import publicly_listed
from .geo_tasks import locate_vehicle
from .search import _int, annotate_from_person, apply_distance, search_vehicles
from .models import Package, Vehicle, VehicleImage
from .serializers import PackageSerializer, VehicleImageSerializer, VehicleOwnerSerializer, VehiclePublicSerializer

PIN_LIMIT = 2000


def _clean_order(order, existing_ids) -> list[int]:
    """A photo order must list exactly the listing's own image ids, once each."""
    if not isinstance(order, list):
        raise ValidationError('Send the photo ids in the new order, as a list.')
    try:
        ids = [int(i) for i in order]
    except (TypeError, ValueError):
        raise ValidationError('Photo ids must be numbers.')
    if len(set(ids)) != len(ids) or set(ids) != set(existing_ids):
        raise ValidationError('The order must list each of this listing\'s photos exactly once.')
    return ids


class VehicleViewSet(ModelViewSet):
    """Public search over listed cars; owners manage their own cars.

    Anyone logged in can list a car: if no organization is given, the user's
    personal organization is used (created on first listing)."""

    parser_classes = [JSONParser, FormParser, MultiPartParser]
    pagination_class = ResultsPagination

    def get_permissions(self):
        if self.action in {'list', 'pins', 'retrieve', 'available_slots', 'calendar', 'similar', 'availability'}:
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

    def get_serializer_context(self):
        context = super().get_serializer_context()
        from .search import is_person_position

        params = self.request.query_params
        if params.get('near') or (params.get('lat') and not is_person_position(params)):
            context['distance_suffix'] = 'away'
        # A car page reads in the unit of the car's own country (US miles, Canada km), whoever looks at it.
        if self.action != 'retrieve' and any(params.get(k) for k in ('near', 'from_near', 'lat', 'from_lat')):
            from .search import person_country

            context['distance_country'] = person_country(params)
        return context

    def _base(self):
        return Vehicle.objects.select_related('organization', 'organization__owner').prefetch_related('images', 'addons')

    def get_queryset(self):
        user = self.request.user
        base = self._base()
        if self.action == 'list':
            return self._search(publicly_listed(base))
        if self.action == 'pins':
            return self._search(publicly_listed(Vehicle.objects.all()))
        if self.action == 'retrieve':
            return annotate_from_person(self._visible(base), self.request.query_params)
        if self.action in {'retrieve', 'available_slots', 'calendar', 'availability'}:
            return self._visible(base)
        # Mutations: own cars only (admins: all).
        if is_admin(user):
            return base
        return base.filter(organization_id__in=org_ids_for(user))

    def _visible(self, base):
        """Cars this caller may see: publicly listed, their own organization's, or any (admins)."""
        user = self.request.user
        if user.is_authenticated:
            if is_admin(user):
                return base
            return (publicly_listed(base) | base.filter(organization_id__in=org_ids_for(user))).distinct()
        return publicly_listed(base)

    def _search(self, queryset):
        params = self.request.query_params
        return annotate_from_person(apply_distance(search_vehicles(queryset, params), params), params)

    # ---- owner actions ---------------------------------------------------
    def create(self, request, *args, **kwargs):
        ensure_can_trade(request.user)  # before checking the form, so the answer says why
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        user = self.request.user
        ensure_can_trade(user)
        require_verified_email(user)
        org_id = self.request.data.get('organization')
        if org_id:
            organization = get_object_or_404(Organization, pk=org_id)
            if not (is_admin(user) or is_org_member(user, organization.id)):
                raise PermissionDenied('You can only list cars for your own organization.')
        else:
            organization = personal_organization_for(user)
        # A new car is always a draft: it goes live only when the owner presses Publish.
        vehicle = serializer.save(organization=organization, is_active=False)
        locate_vehicle(vehicle.pk)

    def perform_update(self, serializer):
        vehicle = serializer.instance
        if not (is_admin(self.request.user) or owns_vehicle(self.request.user, vehicle)):
            raise PermissionDenied('You can only edit your own cars.')
        if not is_admin(self.request.user):
            ensure_can_trade(self.request.user)
        if serializer.validated_data.get('is_active') and not vehicle.is_active:
            if vehicle.published_at is None:
                raise ValidationError({'is_active': 'Use Publish to put a new listing live.'})
            require_verified_email(self.request.user)  # listing it again counts as listing
            rate = serializer.validated_data.get('daily_rate', vehicle.daily_rate)
            if not (rate and rate > 0):
                raise ValidationError({'is_active': 'Set a daily rate before turning the listing on.'})
            if not vehicle.images.exists():
                raise ValidationError({'is_active': 'Add at least one photo before turning the listing on.'})
        vehicle = serializer.save()
        locate_vehicle(vehicle.pk)

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        """First time live: only when nothing is missing. Completing the list never does this by itself."""
        ensure_can_trade(request.user)
        vehicle = self._owned(pk)
        if not is_draft(vehicle):
            raise ValidationError('This listing has already been published.')
        require_verified_email(request.user)
        missing = [i['todo'] for i in owner_checklist(vehicle) if not i['done']]
        if missing:
            raise ValidationError({'detail': 'Finish these first: ' + '; '.join(m.lower() for m in missing) + '.'})
        vehicle.is_active = True
        vehicle.published_at = timezone.now()
        vehicle.save(update_fields=['is_active', 'published_at'])
        return Response(self.get_serializer(vehicle).data)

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
    def pins(self, request):
        """Every car matching the search, as light map pins (no photos, no owner): id, name, price, area."""
        rows = self.get_queryset().values(
            'id', 'year', 'make', 'model', 'daily_rate', 'currency', 'approx_latitude', 'approx_longitude'
        )[:PIN_LIMIT]
        return Response([
            {'id': r['id'], 'name': ' '.join(str(x) for x in (r['year'], r['make'], r['model']) if x),
             'daily_rate': r['daily_rate'], 'currency': r['currency'],
             'approx_latitude': r['approx_latitude'], 'approx_longitude': r['approx_longitude']}
            for r in rows if r['approx_latitude'] is not None
        ])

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
        try:  # judged by the bytes, not the name or the browser's claim
            validate_image_upload(
                file, max_bytes=int(os.getenv('VEHICLE_IMAGE_MAX_BYTES', str(20 * 1024 * 1024)))
            )
            # Resized and re-encoded: no camera metadata or GPS location is ever stored.
            file = clean_photo(file, max_side=PUBLIC_PHOTO_MAX_SIDE)
        except DjangoValidationError as exc:
            raise ValidationError(exc.messages) from exc
        max_images = int(os.getenv('VEHICLE_IMAGE_MAX_COUNT', '20'))
        if vehicle.images.count() >= max_images:
            raise ValidationError(f'A vehicle can have at most {max_images} images.')
        next_pos = (vehicle.images.aggregate(m=Max('position'))['m'] or 0) + 1
        vi = VehicleImage.objects.create(vehicle=vehicle, image=file, position=next_pos)
        vi.versions = build_versions(vi.image)
        vi.save(update_fields=['versions'])
        return Response(VehicleImageSerializer(vi, context={'request': request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='images/(?P<image_id>[0-9]+)/remove')
    def remove_image(self, request, pk=None, image_id=None):
        vehicle = self._owned(pk)
        img = VehicleImage.objects.filter(vehicle=vehicle, id=image_id).first()
        if not img:
            raise ValidationError('Image not found.')
        delete_versions(img.image)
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

    @action(detail=False, methods=['get'], url_path='owner_calendar')
    def owner_calendar(self, request):
        """The caller's own cars: bookings and blocked days in one list (dates inclusive, car's time zone)."""
        from zoneinfo import ZoneInfo

        start = parse_date(request.query_params.get('start', '').strip())
        end = parse_date(request.query_params.get('end', '').strip())
        if not start or not end:
            raise ValidationError('Give start and end as YYYY-MM-DD.')
        if end < start:
            raise ValidationError('The end date is before the start date.')
        if (end - start).days > 185:
            raise ValidationError('Ask for at most 186 days at a time.')
        cars = list(self._base().filter(organization_id__in=org_ids_for(request.user)).order_by('id'))
        by_id = {c.id: c for c in cars}
        window_start = timezone.make_aware(datetime.combine(start - timedelta(days=1), time.min), timezone=ZoneInfo('UTC'))
        window_end = timezone.make_aware(datetime.combine(end + timedelta(days=2), time.min), timezone=ZoneInfo('UTC'))
        entries = []
        for b in Booking.objects.filter(
            vehicle_id__in=by_id, status__in=Booking.HOLDING_STATUSES,
            start_at__lt=window_end, end_at__gt=window_start,
        ).select_related('user').order_by('start_at'):
            tz = ZoneInfo(by_id[b.vehicle_id].timezone or 'UTC')
            first = b.start_at.astimezone(tz).date()
            last = (b.end_at.astimezone(tz) - timedelta(seconds=1)).date()
            if last < start or first > end:
                continue
            entries.append({
                'vehicle_id': b.vehicle_id, 'kind': 'booking', 'start_date': first.isoformat(),
                'end_date': last.isoformat(), 'status': b.status, 'booking_id': b.id,
                'renter_first_name': b.user.first_name or 'Renter',
            })
        for block in BlockedDate.objects.filter(
            vehicle_id__in=by_id, start_date__lte=end, end_date__gte=start,
        ).order_by('start_date'):
            entries.append({
                'vehicle_id': block.vehicle_id, 'kind': 'blocked', 'start_date': block.start_date.isoformat(),
                'end_date': block.end_date.isoformat(), 'block_id': block.id,
            })
        entries.sort(key=lambda e: (e['start_date'], e['vehicle_id']))
        return Response({
            'cars': [{'id': c.id, 'name': c.name, 'timezone': c.timezone or 'UTC'} for c in cars],
            'entries': entries,
        })

    @action(detail=True, methods=['post'], url_path='images/reorder')
    def reorder_images(self, request, pk=None):
        vehicle = self._owned(pk)
        order = request.data.get('order') if hasattr(request.data, 'get') else None
        ids = _clean_order(order, vehicle.images.values_list('id', flat=True))
        for position, image_id in enumerate(ids, start=1):
            VehicleImage.objects.filter(vehicle=vehicle, pk=image_id).update(position=position)
        return Response(VehicleImageSerializer(vehicle.images.order_by('position', 'id'), many=True,
                                               context={'request': request}).data)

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
        """Busy date ranges (no booking details) for the next 180 days. Same visibility as the car page."""
        vehicle = get_object_or_404(self._visible(self._base()), pk=pk)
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

    @action(detail=True, methods=['get'])
    def similar(self, request, pk=None):
        """Public: up to 4 other listed cars, nearest first (within 160 km), then the same era, then the rest."""
        from vrcrides.geocoding import haversine_km, order_similar

        car = get_object_or_404(publicly_listed(self._base()), pk=pk)
        source = (float(car.approx_latitude), float(car.approx_longitude)) if car.approx_latitude is not None else None
        # Rank on three small columns for every listed car, then load only the four picked.
        others = list(publicly_listed(Vehicle.objects.all()).exclude(pk=car.pk)
                      .values_list('id', 'approx_latitude', 'approx_longitude', 'era'))
        picked = order_similar(source, car.era, [
            (pk, (float(lat), float(lng)) if lat is not None else None, era) for pk, lat, lng, era in others])
        by_id = self._base().in_bulk([pk for pk, _ in picked])
        # "From you" only when the visitor gave a place; otherwise the distance is from the car being viewed.
        from .search import person_position

        visitor = person_position(request.query_params)
        rows = []
        for pk, km in picked:
            o = by_id[pk]
            if visitor is not None:
                km = (haversine_km(*visitor, float(o.approx_latitude), float(o.approx_longitude))
                      if o.approx_latitude is not None else None)
            o.distance_km = km
            rows.append(o)
        # One unit on a car page: the unit of the car being viewed (US miles, Canada km), for every similar car.
        context = {'request': request, 'distance_country': car.country}
        if visitor is None:
            context['distance_suffix'] = 'from this car'
        return Response(VehiclePublicSerializer(rows, many=True, context=context).data)

    @action(detail=True, methods=['get'])
    def availability(self, request, pk=None):
        """Busy times (trips plus the turnaround gap, and owner blocks; no booking details) and which days are
        taken or partly taken, for `from`..`to` (at most 180 days). Same visibility as the car page."""
        from bookings.availability import MAX_RANGE_DAYS, day_states, tz_of
        from vrcrides.timezones import timezone_label

        vehicle = get_object_or_404(self._visible(self._base()), pk=pk)
        today = timezone.now().astimezone(tz_of(vehicle)).date()
        first = parse_date(request.query_params.get('from', '') or '') or today
        first = max(first, today)
        last = parse_date(request.query_params.get('to', '') or '') or first + timedelta(days=90)
        last = min(max(last, first), first + timedelta(days=MAX_RANGE_DAYS))
        busy, states = day_states(vehicle, first, last)
        tz = tz_of(vehicle)
        return Response({
            'timezone': vehicle.timezone or 'UTC', 'timezone_label': timezone_label(vehicle.timezone),
            'pickup_hours': {'start': vehicle.pickup_hours_start.strftime('%H:%M'),
                             'end': vehicle.pickup_hours_end.strftime('%H:%M')},
            'turnaround_hours': vehicle.turnaround_hours,
            'busy': [{'start': s.astimezone(tz).isoformat(), 'end': e.astimezone(tz).isoformat()} for s, e in busy],
            'days': states,
        })

    @action(detail=True, methods=['get'], url_path='available_slots')
    def available_slots(self, request, pk=None):
        """Suggested free date ranges (respects bookings and owner blocks). Same visibility as the car page."""
        vehicle = get_object_or_404(self._visible(self._base()), pk=pk)
        slot_days = max(vehicle.min_days, min(14, _int(request.query_params.get('slot_days')) or 3))
        limit = max(1, min(20, _int(request.query_params.get('limit')) or 5))
        after_date = parse_date(request.query_params.get('after', '').strip()) or timezone.now().date()
        after_date = max(after_date, timezone.now().date() + timedelta(days=1))
        # Same rules as a date-only booking: the default pickup time, the owner's hours and the gap between trips.
        from bookings import availability as av

        at = av.default_time(vehicle)
        last_date = after_date + timedelta(days=120)
        busy = av.busy_intervals(vehicle, av.local_dt(vehicle, after_date, time.min),
                                 av.local_dt(vehicle, last_date + timedelta(days=slot_days + 1), time.min))
        now = timezone.now()
        slots = []
        day = after_date
        while len(slots) < limit and day < last_date:
            s_at = av.local_dt(vehicle, day, at)
            e_at = av.local_dt(vehicle, day + timedelta(days=slot_days), at)
            if av.free_given(vehicle, busy, s_at, e_at, now):
                slots.append({'start_date': day.isoformat(),
                              'end_date': (day + timedelta(days=slot_days)).isoformat()})
                day += timedelta(days=slot_days)
            else:
                day += timedelta(days=1)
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


class MapMetaView(APIView):
    """Which geocoding provider the API uses (information only; the web map has its own key)."""

    permission_classes = [AllowAny]

    def get(self, request):
        from vrcrides.geocoding import provider

        return Response({'provider': provider()})


class RegionsView(APIView):
    """States and provinces for the US and Canada (signup, listing and search forms)."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({
            'countries': [{'code': 'US', 'name': 'United States', 'currency': 'USD', 'distance_unit': 'mi'},
                          {'code': 'CA', 'name': 'Canada', 'currency': 'CAD', 'distance_unit': 'km'}],
            'regions': regions_payload(),
            'eras': ERAS,
        })
