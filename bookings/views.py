from accounts.verification import require_verified_email
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from assets.models import Package, Vehicle
from vrcrides.access import ensure_can_trade, is_admin, org_ids_for, owns_vehicle

from .models import Booking
from .pricing import PricingError, compute_quote, local_window
from .serializers import BookingCreateSerializer, BookingEventSerializer, BookingSerializer
from .services import (
    BookingError,
    accept_request,
    cancel_booking,
    cancellation_preview,
    create_booking,
    decline_request,
)


def _resolve_window(vehicle, data):
    """Pickup and return from `start_date`+`start_time` / `end_date`+`end_time` (car's local time; a missing
    time is 10:00 AM, or the start of the owner's pickup hours), which must fall inside the owner's pickup hours on
    the quarter hour. Legacy ISO `start_at`/`end_at` (older apps) skip the hour rules; the turnaround gap and every
    other check still apply in create_booking."""
    from .availability import TimeError, check_times, default_time, local_dt, parse_clock

    start_at, end_at = data.get('start_at'), data.get('end_at')
    if isinstance(start_at, str):
        start_at = parse_datetime(start_at)
    if isinstance(end_at, str):
        end_at = parse_datetime(end_at)
    try:
        if not (start_at and end_at):
            start_date, end_date = data.get('start_date'), data.get('end_date')
            if isinstance(start_date, str):
                start_date = parse_date(start_date)
            if isinstance(end_date, str):
                end_date = parse_date(end_date)
            if not (start_date and end_date):
                raise ValidationError('Provide start_date and end_date.')
            start_time = parse_clock(data.get('start_time')) or default_time(vehicle)
            end_time = parse_clock(data.get('end_time')) or default_time(vehicle)
            if (end_date, end_time) <= (start_date, start_time):
                raise ValidationError('Return must be after pickup.')
            start_at, end_at = local_dt(vehicle, start_date, start_time), local_dt(vehicle, end_date, end_time)
            check_times(vehicle, start_at, end_at)
    except TimeError as exc:
        raise ValidationError(str(exc)) from exc
    return start_at, end_at


ADMIN_SORTS = {'start_at': ('start_at', 'id'), '-start_at': ('-start_at', '-id'),
               'created': ('created_at', 'id'), '-created': ('-created_at', '-id'),
               'total': ('total_amount', 'id'), '-total': ('-total_amount', '-id')}


def _admin_filters(queryset, params):
    """Admin console: ?q= (booking number, renter or owner email or name, car), ?from= / ?to= (pickup date,
    YYYY-MM-DD, in the car's zone as stored) and ?sort= (see ADMIN_SORTS)."""
    from datetime import date

    from rest_framework.exceptions import ValidationError

    q = (params.get('q') or '').strip()
    if q:
        match = (Q(user__email__iexact=q) | Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q)
                 | Q(user__guest_email__iexact=q) | Q(vehicle__make__icontains=q) | Q(vehicle__model__icontains=q)
                 | Q(vehicle__organization__owner__email__iexact=q) | Q(vehicle__organization__name__icontains=q))
        if q.lstrip('#').isdigit():
            match = Q(pk=int(q.lstrip('#')))
        queryset = queryset.filter(match)
    for key, lookup in (('from', 'start_at__date__gte'), ('to', 'start_at__date__lt')):
        value = params.get(key)
        if value:
            try:
                queryset = queryset.filter(**{lookup: date.fromisoformat(value)})
            except ValueError:
                raise ValidationError({key: 'Use a date like 2027-01-31.'})
    view = params.get('view')
    if view == 'attention':
        from adminops.console import bookings_needing_action

        queryset = queryset.filter(pk__in=bookings_needing_action())
    elif view == 'owner':
        from adminops.console import bookings_waiting_for_owner

        queryset = queryset.filter(pk__in=bookings_waiting_for_owner())
    elif view == 'current':
        queryset = queryset.filter(status__in=('requested', 'awaiting_payment', 'held', 'confirmed', 'in_progress'))
    sort = params.get('sort')
    if sort in ADMIN_SORTS:
        queryset = queryset.order_by(*ADMIN_SORTS[sort])
    elif view in ('current', 'attention'):
        queryset = queryset.order_by('start_at', 'id')  # what is happening now and next comes first
    return queryset


class BookingViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, GenericViewSet):
    """One account, two sides: `?as=renter` (my trips) or `?as=owner` (bookings of
    my cars). Without `as`, both. Admins see everything with `?scope=all`."""

    serializer_class = BookingSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Booking.objects.select_related('vehicle', 'vehicle__organization', 'user', 'package').prefetch_related(
            'vehicle__images'
        ).order_by('-start_at', '-id')
        as_role = self.request.query_params.get('as')
        renter_q = Q(user=user)
        owner_q = Q(vehicle__organization_id__in=org_ids_for(user))
        if is_admin(user) and (self.request.query_params.get('scope') == 'all' or as_role is None and self.action != 'list'):
            scoped = queryset
        elif as_role == 'renter':
            scoped = queryset.filter(renter_q)
        elif as_role == 'owner':
            scoped = queryset.filter(owner_q)
        else:
            scoped = queryset.filter(renter_q | owner_q)
        status_filter = self.request.query_params.get('status')
        if status_filter:
            scoped = scoped.filter(status__in=[s.strip() for s in status_filter.split(',') if s.strip()])
        when = self.request.query_params.get('when')
        from django.utils import timezone

        if when == 'upcoming':
            scoped = scoped.filter(end_at__gte=timezone.now())
        elif when == 'past':
            scoped = scoped.filter(end_at__lt=timezone.now())
        if is_admin(user):
            scoped = _admin_filters(scoped, self.request.query_params)
        return scoped.distinct()

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'viewer': self.request.user}

    def create(self, request, *args, **kwargs):
        ensure_can_trade(request.user)
        require_verified_email(request.user)
        serializer = BookingCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        vehicle = get_object_or_404(Vehicle.objects.select_related('organization'), pk=data['vehicle'])
        package = None
        if data.get('package'):
            package = get_object_or_404(Package, pk=data['package'])
        start_at, end_at = _resolve_window(vehicle, data)
        try:
            booking = create_booking(
                user=request.user, vehicle=vehicle, start_at=start_at, end_at=end_at, package=package,
                message=data.get('message', ''),
            )
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(BookingSerializer(booking, context=self.get_serializer_context()).data,
                        status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny])
    def quote(self, request):
        """Public price breakdown for a car and dates (same calculation as booking)."""
        vehicle_id = request.query_params.get('vehicle')
        if not vehicle_id:
            raise ValidationError('vehicle is required.')
        vehicle = get_object_or_404(Vehicle, pk=vehicle_id)
        package = None
        if request.query_params.get('package'):
            package = get_object_or_404(Package, pk=request.query_params['package'])
        start_at, end_at = _resolve_window(vehicle, request.query_params)
        try:
            quote = compute_quote(vehicle=vehicle, start_at=start_at, end_at=end_at, package=package)
        except PricingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(quote.public_dict())

    def _get_for_action(self, pk):
        booking = get_object_or_404(Booking.objects.select_related('vehicle', 'vehicle__organization', 'user'), pk=pk)
        if self.get_queryset().filter(pk=booking.pk).exists() or is_admin(self.request.user):
            return booking
        raise PermissionDenied('Not your booking.')

    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        booking = self._get_for_action(pk)
        try:
            booking = accept_request(booking, actor=request.user)
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(BookingSerializer(booking, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        booking = self._get_for_action(pk)
        try:
            booking = decline_request(booking, actor=request.user, reason=request.data.get('reason', '')[:1000])
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(BookingSerializer(booking, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """Removed: only a successful payment confirms a booking."""
        raise ValidationError('Bookings are confirmed automatically when payment succeeds.')

    @action(detail=True, methods=['get'], url_path='cancel_preview')
    def cancel_preview(self, request, pk=None):
        booking = self._get_for_action(pk)
        try:
            data = cancellation_preview(booking, user=request.user, as_role=request.query_params.get('as'))
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        booking = self._get_for_action(pk)
        reason = (request.data.get('reason') or '')[:1000]
        acting_admin = is_admin(request.user) and not owns_vehicle(request.user, booking.vehicle) \
            and booking.user_id != request.user.pk
        if acting_admin and not reason.strip():
            raise ValidationError({'reason': 'Give a reason. Both sides see it, and it stays in the history.'})
        before = booking.status
        try:
            booking = cancel_booking(booking, user=request.user, reason=reason, as_role=request.data.get('as'))
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        if acting_admin:
            from adminops.audit import record

            record(actor=request.user, action='booking.cancel', obj=booking, before=before, after=booking.status,
                   reason=reason, extra={'refund': str(booking.refund_amount)})
        return Response({
            'ok': True,
            'status': booking.status,
            'refund_amount': str(booking.refund_amount),
            'booking': BookingSerializer(booking, context=self.get_serializer_context()).data,
        })

    @action(detail=True, methods=['get'])
    def receipt(self, request, pk=None):
        """Itemized receipt (renter view; owners also see commission and payout)."""
        from payments.money import refunded

        booking = self._get_for_action(pk)
        role = BookingSerializer(context={'viewer': request.user}).get_viewer_role(booking)
        lines = [
            {'label': f'{booking.days} day(s) rental', 'amount': str(booking.subtotal)},
        ]
        if booking.addon_amount:
            lines.append({'label': f'Add-on: {booking.package.name if booking.package else "add-on"}',
                          'amount': str(booking.addon_amount)})
        lines.append({'label': 'Service fee', 'amount': str(booking.service_fee)})
        lines.append({'label': f'Tax ({booking.tax_percent}%)', 'amount': str(booking.tax_amount)})
        data = {
            'booking_id': booking.id,
            'vehicle': booking.vehicle.name,
            'start_at': booking.start_at,
            'end_at': booking.end_at,
            'currency': booking.currency,
            'lines': lines,
            'total': str(booking.total_amount),
            'refunded': str(refunded(booking)),
            'security_deposit_hold': str(booking.deposit_amount),
            'status': booking.status,
        }
        if role in ('owner', 'admin'):
            from payments.money import booking_split

            split = booking_split(booking)  # after refunds, the same numbers the payout uses
            data['commission'] = str(split['commission'])
            data['owner_payout'] = str(split['owner_share'])
        return Response(data)

    @action(detail=True, methods=['get'])
    def events(self, request, pk=None):
        booking = self._get_for_action(pk)
        return Response(BookingEventSerializer(booking.events.all(), many=True).data)

    # ---- Phase 3: trust (requirements, insurance, check-in/out, claims, reviews) ----

    @action(detail=True, methods=['get'])
    def requirements(self, request, pk=None):
        """What the renter must still do before paying (licence, insurance)."""
        from trips.eligibility import requirements

        booking = self._get_for_action(pk)
        return Response(requirements(booking))

    @action(detail=True, methods=['get', 'post'])
    def insurance(self, request, pk=None):
        from insurance.serializers import BookingInsuranceSerializer
        from insurance.views import submit_renter_proof

        booking = self._get_for_action(pk)
        if request.method == 'POST':
            data, code = submit_renter_proof(booking, request.user, request.data)
            return Response(data, status=code)
        record = getattr(booking, 'insurance', None)  # reverse one-to-one: None when missing
        return Response(BookingInsuranceSerializer(record).data if record else None)

    @action(detail=True, methods=['get', 'post'])
    def checks(self, request, pk=None):
        """Pickup and return records. POST: record yours (photos of the car and the odometer), or confirm the other
        side's record with confirm=true."""
        from trips.serializers import TripCheckInputSerializer, TripCheckSerializer
        from trips.services import record_check

        booking = self._get_for_action(pk)
        if request.method == 'POST':
            data = request.data
            payload = {k: data.get(k) for k in ('kind', 'odometer', 'fuel_level', 'notes', 'confirm',
                                                'early_return_ok') if data.get(k) not in (None, '')}
            payload['photos'] = request.FILES.getlist('photos')
            kinds = data.getlist('photo_kinds') if hasattr(data, 'getlist') else data.get('photo_kinds')
            if kinds:
                payload['photo_kinds'] = kinds
            serializer = TripCheckInputSerializer(data=payload)
            serializer.is_valid(raise_exception=True)
            try:
                check = record_check(booking=booking, user=request.user, **serializer.validated_data)
            except BookingError as exc:
                raise ValidationError(str(exc)) from exc
            return Response(TripCheckSerializer(check).data, status=status.HTTP_201_CREATED)
        return Response(TripCheckSerializer(booking.checks.prefetch_related('photos'), many=True).data)

    @action(detail=True, methods=['post'], url_path='accept_difference')
    def accept_difference(self, request, pk=None):
        from trips.serializers import TripCheckSerializer
        from trips.services import accept_difference

        booking = self._get_for_action(pk)
        try:
            check = accept_difference(booking=booking, user=request.user, kind=request.data.get('kind', ''))
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(TripCheckSerializer(check).data)

    @action(detail=True, methods=['post'], url_path=r'checks/(?P<check_id>\d+)/correct')
    def correct_check(self, request, pk=None, check_id=None):
        from trips.models import TripCheck
        from trips.serializers import ReadingCorrectionSerializer, TripCheckSerializer
        from trips.services import correct_reading

        booking = self._get_for_action(pk)
        check = TripCheck.objects.filter(booking=booking, pk=check_id).first()
        if check is None:
            raise NotFound()
        data = ReadingCorrectionSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            check = correct_reading(check=check, user=request.user, **data.validated_data)
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(TripCheckSerializer(check).data)

    @action(detail=True, methods=['post'], url_path='deposit_card')
    def deposit_card(self, request, pk=None):
        """After a failed deposit hold, the renter gives another card and the hold is tried again at once."""
        from payments.services import PaymentError, replace_deposit_card, test_payments_active

        booking = self._get_for_action(pk)
        method = request.data.get('payment_method_id') or ''
        if test_payments_active() and request.data.get('test_outcome') in ('approve', 'decline'):
            # QA only: "Test payment, no real money" stands in for a card form.
            method = 'pm_test_card' if request.data['test_outcome'] == 'approve' else 'pm_test_decline'
        try:
            deposit = replace_deposit_card(booking, user=request.user, payment_method_id=method)
        except PaymentError as exc:
            raise ValidationError(str(exc)) from exc
        booking.refresh_from_db()
        return Response({'deposit_status': deposit.status if deposit else None,
                         'booking': BookingSerializer(booking, context=self.get_serializer_context()).data})

    @action(detail=True, methods=['post'], url_path='damage_claim')
    def damage_claim(self, request, pk=None):
        from trips.serializers import DamageClaimInputSerializer, DamageClaimSerializer
        from trips.services import open_damage_claim

        booking = self._get_for_action(pk)
        payload = {k: request.data.get(k) for k in ('description', 'amount_requested')}
        payload['photos'] = request.FILES.getlist('photos')
        serializer = DamageClaimInputSerializer(data=payload)
        serializer.is_valid(raise_exception=True)
        v = serializer.validated_data
        try:
            claim = open_damage_claim(booking=booking, user=request.user, description=v['description'],
                                      amount=v['amount_requested'], photos=v.get('photos', []))
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        return Response(DamageClaimSerializer(claim).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['get', 'post'])
    def reviews(self, request, pk=None):
        from trips.serializers import ReviewInputSerializer, ReviewSerializer
        from trips.services import submit_review

        booking = self._get_for_action(pk)
        if request.method == 'POST':
            serializer = ReviewInputSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                review = submit_review(booking=booking, user=request.user, **serializer.validated_data)
            except BookingError as exc:
                raise ValidationError(str(exc)) from exc
            return Response(ReviewSerializer(review).data, status=status.HTTP_201_CREATED)
        return Response(ReviewSerializer(booking.reviews.select_related('author'), many=True).data)
