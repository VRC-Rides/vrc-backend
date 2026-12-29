"""Checkout without an account and the guest's private trip link (docs/guest-booking-api.md)."""

import hashlib
from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotAuthenticated, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle, SimpleRateThrottle
from rest_framework.views import APIView

from assets.listing import listing_issues
from assets.models import Package, Vehicle

from . import guest
from .guest_auth import TripAuth
from .models import Booking
from .pricing import PricingError, compute_quote
from .serializers import BookingSerializer
from .services import BookingError, blocked_overlap, cancellation_preview, create_booking, local_time_text
from .views import _resolve_window

TRUE = ('1', 'true', 'yes', 'on')


def _flag(value) -> bool:
    return str(value or '').strip().lower() in TRUE


def _needs_insurance(vehicle, start_at, end_at) -> bool:
    if not settings.BOOKINGS_REQUIRE_INSURANCE:
        return False
    from trips.eligibility import owner_policy_for

    return owner_policy_for(SimpleNamespace(vehicle=vehicle, start_at=start_at, end_at=end_at)) is None


def _problems(vehicle, start_at, end_at, quote, exclude_id=None) -> list[str]:
    problems = []
    if start_at <= timezone.now():
        problems.append('Pickup must be in the future.')
    from payments.models import OrganizationPaymentSettings

    if listing_issues(vehicle):
        problems.append('This car is not available for booking right now.')
    elif not getattr(OrganizationPaymentSettings.objects.filter(organization_id=vehicle.organization_id).first(),
                     'payouts_ready', False):
        problems.append("The owner's payout account is not ready, so this car can't be booked yet.")
    if quote is not None and quote.days < vehicle.min_days:
        problems.append(f'This car has a minimum of {vehicle.min_days} day(s).')
    if is_taken(vehicle, start_at, end_at, exclude_id=exclude_id):
        problems.append(TAKEN_TEXT)
    return problems


TAKEN_TEXT = 'This car is already booked for some of these dates and times.'


def is_taken(vehicle, start_at, end_at, exclude_id=None) -> bool:
    from .availability import conflicts

    return conflicts(vehicle, start_at, end_at, exclude_id=exclude_id)


def suggestions(request, vehicle, start_at, end_at) -> dict:
    """When the chosen time is taken: the nearest free windows for this car and other cars free then."""
    from assets.serializers import VehiclePublicSerializer

    from .availability import free_alternatives, nearest_windows

    cars = free_alternatives(vehicle, start_at, end_at)
    data = VehiclePublicSerializer(cars, many=True, context={'request': request, 'distance_suffix': 'from this car'}).data
    for row, car in zip(data, cars):
        row['total'] = car.quote_total
    return {'nearest': nearest_windows(vehicle, start_at, end_at), 'alternatives': data}


def _clock_text(vehicle, moment) -> str:
    from .availability import tz_of

    local = moment.astimezone(tz_of(vehicle))
    return f'{local.hour % 12 or 12}:{local.minute:02d} {"AM" if local.hour < 12 else "PM"}'


def _window(request_data, vehicle):
    try:
        return _resolve_window(vehicle, request_data)
    except (TypeError, ValueError) as exc:
        raise ValidationError('Choose pickup and return dates.') from exc


class CheckoutView(APIView):
    """GET /api/checkout/: car, dates, full price and what this booking needs. No account needed."""

    permission_classes = [AllowAny]

    def get(self, request):
        from payments.services import hold_text
        from users.models import DriverLicense
        from vrcrides.timezones import timezone_label

        vehicle_id = request.query_params.get('vehicle')
        if not vehicle_id or not str(vehicle_id).isdigit():
            raise ValidationError('vehicle is required.')
        vehicle = get_object_or_404(Vehicle.objects.select_related('organization'), pk=vehicle_id)
        package = None
        if request.query_params.get('package'):
            package = get_object_or_404(Package, pk=request.query_params['package'], vehicle=vehicle)
        start_at, end_at = _window(request.query_params, vehicle)
        try:
            quote = compute_quote(vehicle=vehicle, start_at=start_at, end_at=end_at, package=package)
        except PricingError as exc:
            raise ValidationError(str(exc)) from exc
        user = request.user if request.user.is_authenticated else None
        # The person's own unpaid booking for exactly this car and time (Back from the card, another tab): it does
        # not make the dates "taken" for them. Anyone else still sees them taken, and never whose booking it is.
        from .services import own_unpaid

        own = own_unpaid(user, vehicle).filter(start_at=start_at, end_at=end_at).first()
        problems = _problems(vehicle, start_at, end_at, quote, exclude_id=own.id if own else None)
        licence = DriverLicense.objects.filter(user=user).first() if user else None
        self_drive = vehicle.drive_mode == 'self_drive'
        have = {
            'license_status': licence.status if licence else None,
            'phone': bool(user and user.phone_number),
            'name': bool(user and user.first_name and user.last_name),
        }
        needs = {
            'license': self_drive and (licence is None or licence.status == DriverLicense.Status.REJECTED),
            'insurance': _needs_insurance(vehicle, start_at, end_at),
            'phone': not have['phone'],
            'name': not have['name'],
        }
        image = vehicle.images.first()
        preview = SimpleNamespace(currency=quote.currency, total_amount=quote.total)
        # What a booking made now would wait for: the owner (request cars), the license, the renter's insurance.
        doc_waits = ((['license'] if self_drive and (licence is None or licence.status != DriverLicense.Status.APPROVED)
                      else []) + (['insurance'] if needs['insurance'] else []))
        waits = ([] if vehicle.instant_book else ['owner']) + doc_waits
        return Response({
            'vehicle': {'id': vehicle.id, 'name': vehicle.name, 'city': vehicle.city, 'instant_book': vehicle.instant_book,
                        'drive_mode': vehicle.drive_mode, 'min_renter_age': vehicle.min_renter_age,
                        'image': request.build_absolute_uri(image.image.url) if image else None},
            'start_at': start_at.isoformat(), 'end_at': end_at.isoformat(),
            'pickup_text': local_time_text(vehicle, start_at), 'return_text': local_time_text(vehicle, end_at),
            'timezone_label': timezone_label(vehicle.timezone),
            'quote': quote.public_dict(),
            'available': not problems, 'problems': problems,
            **(suggestions(request, vehicle, start_at, end_at) if TAKEN_TEXT in problems else
               {'nearest': [], 'alternatives': []}),
            'start_time_text': _clock_text(vehicle, start_at), 'end_time_text': _clock_text(vehicle, end_at),
            'pickup_hours': {'start': vehicle.pickup_hours_start.strftime('%H:%M'),
                             'end': vehicle.pickup_hours_end.strftime('%H:%M')},
            'needs': needs, 'have': have,
            'hold_text': hold_text(preview, waits),
            'approval_text': ('The owner approves each request. We charge your card only after they accept'
                              + (' and your documents are approved.' if doc_waits else '.'))
                             if not vehicle.instant_book else
                             ('Instant booking: no owner approval.'
                              + (' Confirmed once your documents are approved.' if doc_waits else '')),
            'payment_window_minutes': settings.BOOKING_PAYMENT_WINDOW_MINUTES,
            'qa_tools': guest.qa_tools_on(),
            'own_booking': {'id': own.id, 'expires_at': own.expires_at.isoformat()} if own else None,
        })


class GuestEmailThrottle(SimpleRateThrottle):
    """Guest bookings per email address (on top of the per-address limit)."""

    scope = 'guest_booking_email'

    def get_cache_key(self, request, view):
        email = str(request.data.get('email') or '').strip().lower()
        if not email:
            return None
        return self.cache_format % {'scope': self.scope, 'ident': hashlib.sha256(email.encode()).hexdigest()}


class GuestBookingSerializer(serializers.Serializer):
    vehicle = serializers.IntegerField()
    package = serializers.IntegerField(required=False, allow_null=True)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    start_at = serializers.DateTimeField(required=False)
    end_at = serializers.DateTimeField(required=False)
    start_time = serializers.CharField(required=False, allow_blank=True, max_length=5)
    end_time = serializers.CharField(required=False, allow_blank=True, max_length=5)
    first_name = serializers.CharField(max_length=120)
    last_name = serializers.CharField(max_length=120)
    email = serializers.EmailField(max_length=254)
    phone = serializers.CharField(max_length=20)
    message = serializers.CharField(required=False, allow_blank=True, max_length=2000)
    accept_terms = serializers.BooleanField()
    use_sample_documents = serializers.BooleanField(required=False, default=False)

    def validate_accept_terms(self, value):
        if not value:
            raise serializers.ValidationError('You must accept the Terms to book.')
        return value

    def validate_phone(self, value):
        digits = [c for c in value if c.isdigit()]
        if len(digits) < 7:
            raise serializers.ValidationError('Enter a phone number the owner can reach you on.')
        return value.strip()

    def validate(self, attrs):
        if not ((attrs.get('start_date') and attrs.get('end_date')) or (attrs.get('start_at') and attrs.get('end_at'))):
            raise serializers.ValidationError('Choose pickup and return dates.')
        return attrs


class GuestBookingView(APIView):
    """POST /api/guest/bookings/: book as a guest. Rate limited per address and per email."""

    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    throttle_scope = 'guest_booking'

    def get_throttles(self):
        return [ScopedRateThrottle(), GuestEmailThrottle()]

    def post(self, request):
        from insurance.serializers import BookingInsuranceSerializer
        from insurance.models import BookingInsurance
        from trips.eligibility import hold_blockers
        from users.models import ReviewStatus
        from users.serializers import DriverLicenseSerializer

        base = GuestBookingSerializer(data=request.data)
        base.is_valid(raise_exception=True)
        data = base.validated_data
        vehicle = get_object_or_404(Vehicle.objects.select_related('organization'), pk=data['vehicle'])
        package = None
        if data.get('package'):
            package = get_object_or_404(Package, pk=data['package'], vehicle=vehicle)
        start_at, end_at = _window(data, vehicle)
        sample = data.get('use_sample_documents') and guest.qa_tools_on()
        if data.get('use_sample_documents') and not sample:
            raise ValidationError({'use_sample_documents': 'Sample documents are only for the QA site.'})
        needs_license = vehicle.drive_mode == 'self_drive'
        needs_insurance = _needs_insurance(vehicle, start_at, end_at)

        licence_data = insurance_data = None
        if needs_license and not sample:
            licence_form = DriverLicenseSerializer(data={
                'legal_name': request.data.get('legal_name') or f"{data['first_name']} {data['last_name']}",
                **{k: request.data.get(k) for k in ('license_number', 'issuing_country', 'issuing_region',
                                                     'expiry_date', 'date_of_birth') if request.data.get(k)},
                **{k: request.FILES[k] for k in ('front_image', 'back_image') if k in request.FILES},
            })
            licence_form.is_valid(raise_exception=True)
            licence_data = licence_form.validated_data
            if not licence_data.get('front_image'):
                raise ValidationError({'front_image': "Upload a photo of the front of your driver's license."})
        if needs_insurance and not sample:
            insurance_form = BookingInsuranceSerializer(data={
                'provider_name': request.data.get('insurance_provider') or '',
                'policy_number': request.data.get('insurance_policy_number') or '',
                **({'proof_document': request.FILES['insurance_document']} if 'insurance_document' in request.FILES else {}),
            })
            insurance_form.is_valid(raise_exception=True)
            insurance_data = insurance_form.validated_data
            if not insurance_data.get('provider_name'):
                raise ValidationError({'insurance_provider': 'Enter your insurer.'})
            if not insurance_data.get('proof_document'):
                raise ValidationError({'insurance_document': 'Upload your insurance card or policy document.'})

        try:
            with transaction.atomic():
                user = guest.create_guest_user(email=data['email'], first_name=data['first_name'].strip(),
                                               last_name=data['last_name'].strip(), phone=data['phone'])
                if needs_license:
                    if sample:
                        guest.sample_license(user)
                    else:
                        from users.models import DriverLicense

                        DriverLicense.objects.create(user=user, status=ReviewStatus.PENDING, **licence_data)
                booking = create_booking(user=user, vehicle=vehicle, start_at=start_at, end_at=end_at,
                                         package=package, message=data.get('message', ''))
                if needs_insurance:
                    if sample:
                        guest.sample_insurance(booking, user)
                    else:
                        BookingInsurance.objects.create(booking=booking, source=BookingInsurance.Source.RENTER_PROOF,
                                                        status=BookingInsurance.Status.SUBMITTED, submitted_by=user,
                                                        **insurance_data)
                blockers = hold_blockers(booking)
                if blockers:
                    raise BookingError(' '.join(blockers))
                token = guest.issue_link(booking, proven=False)
                shown = guest.issue_link(booking, proven=True) if guest.qa_tools_on() else None
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        body = {
            'booking': BookingSerializer(booking, context={'viewer': user, 'request': request}).data,
            'trip_token': token,
            'payment_window_minutes': settings.BOOKING_PAYMENT_WINDOW_MINUTES,
        }
        if shown:  # QA sends no emails: show the private link the guest would get by email
            body['trip_link'] = f'/trip/{shown}'
        return Response(body, status=status.HTTP_201_CREATED)


def _trip(request) -> TripAuth:
    if not isinstance(request.auth, TripAuth):
        raise NotAuthenticated('Open your trip with its private link.')
    return request.auth


def _mask(email: str) -> str:
    name, _, domain = email.partition('@')
    return f'{name[:1]}***@{domain}' if domain else '***'


class GuestTripView(APIView):
    """GET /api/guest/trip/: the trip the link opens, and nothing else."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from insurance.models import BookingInsurance
        from messaging.models import Conversation
        from payments.models import Payment
        from payments.serializers import PaymentSerializer
        from users.models import DriverLicense

        auth = _trip(request)
        booking = Booking.objects.select_related('vehicle', 'vehicle__organization', 'user').get(pk=auth.booking_id)
        payment = Payment.objects.filter(booking=booking).order_by('-id').first()
        licence = DriverLicense.objects.filter(user=booking.user).first()
        record = BookingInsurance.objects.filter(booking=booking).first()
        conversation = Conversation.objects.filter(booking=booking).values_list('id', flat=True).first()
        try:
            cancellation_preview(booking, user=request.user)
            can_cancel = True
        except BookingError:
            can_cancel = False
        return Response({
            'booking': BookingSerializer(booking, context={'viewer': request.user, 'request': request}).data,
            'payment': PaymentSerializer(payment, context={'viewer': request.user}).data if payment else None,
            'license_status': licence.status if licence else None,
            'insurance_status': record.status if record else None,
            'conversation_id': conversation,
            'can_cancel': can_cancel,
            'link_proven': auth.proven,
            'can_add_password': True,
            'email_hint': _mask(booking.user.guest_email),
            'qa_tools': guest.qa_tools_on(),
            'own_booking': {'id': own.id, 'expires_at': own.expires_at.isoformat()} if own else None,
        })


class GuestTripReplaceView(APIView):
    """POST /api/guest/trip/replace/: revoke every link of the trip, return a new one (and email it)."""

    permission_classes = [IsAuthenticated]
    throttle_scope = 'guest_link'

    def get_throttles(self):
        return [ScopedRateThrottle()]

    def post(self, request):
        from notifications.services import notify

        auth = _trip(request)
        booking = Booking.objects.select_related('vehicle').get(pk=auth.booking_id)
        token = guest.replace_links(booking, proven=auth.proven)
        notify(user=booking.user, event='guest_trip_link', context=_trip_context(booking))
        return Response({'trip_token': token})


def _trip_context(booking) -> dict:
    from .services import local_day

    return {'booking_id': booking.id, 'vehicle_name': booking.vehicle.name,
            'start_date': local_day(booking.vehicle, booking.start_at),
            'end_date': local_day(booking.vehicle, booking.end_at)}


class GuestTripLostView(APIView):
    """POST /api/guest/trip/lost/ {email}: email fresh links for that email's guest trips. Always the same reply."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = 'guest_link'

    def get_throttles(self):
        return [ScopedRateThrottle()]

    def post(self, request):
        from notifications.services import notify

        email = str(request.data.get('email') or '').strip().lower()
        if '@' in email:
            recent = timezone.now() - timedelta(days=settings.GUEST_LINK_DAYS_AFTER_TRIP)
            for booking in Booking.objects.filter(user__is_guest=True, user__guest_email__iexact=email,
                                                  end_at__gte=recent).select_related('vehicle', 'user')[:10]:
                notify(user=booking.user, event='guest_trip_link', context=_trip_context(booking))
        return Response({'detail': 'If that email has guest trips, we sent their links to it.'})


class GuestKeepView(APIView):
    """POST /api/guest/trip/keep/: "Add a password to keep your trips"."""

    permission_classes = [IsAuthenticated]
    throttle_scope = 'guest_link'

    def get_throttles(self):
        return [ScopedRateThrottle()]

    def post(self, request):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        from accounts.auth_views import _set_auth_cookies, _user_response_payload
        from accounts.tokens import issue_tokens
        from notifications.services import notify

        auth = _trip(request)
        booking = Booking.objects.select_related('vehicle', 'user').get(pk=auth.booking_id)
        guest_user = booking.user
        if not auth.proven or guest.account_for_email(guest_user.guest_email):
            # Not proven yet (anyone can type any email), or the email has an account we must not touch or reveal:
            # the same answer either way, and the email explains the next step.
            notify(user=guest_user, event='guest_keep_trip', context={
                **_trip_context(booking), 'has_account': bool(guest.account_for_email(guest_user.guest_email))})
            return Response({'status': 'email_sent'})
        password = str(request.data.get('password') or '')
        try:
            validate_password(password, user=guest_user)
        except DjangoValidationError as exc:
            raise ValidationError({'password': list(exc.messages)}) from exc
        if len(password) < 8:
            raise ValidationError({'password': ['Use at least 8 characters.']})
        user = guest.convert_to_account(guest_user, password=password)
        if user is None:
            return Response({'status': 'email_sent'})
        refresh = issue_tokens(user)
        response = Response({'status': 'account_created', 'user': _user_response_payload(user),
                             'access': str(refresh.access_token), 'refresh': str(refresh)})
        _set_auth_cookies(response, str(refresh.access_token), str(refresh))
        return response


class GuestClaimView(APIView):
    """POST /api/guest/trip/claim/ (logged in, X-Trip-Token from an emailed link): add the trip to this account."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if isinstance(request.auth, TripAuth) or request.user.is_guest:
            raise PermissionDenied('Log in to your account first.')
        link = guest.find_link(request.headers.get('X-Trip-Token', ''))
        if (link is None or not link.proven
                or link.booking.user.guest_email.lower() != (request.user.email or '').lower()):
            raise ValidationError('This trip link cannot be added to this account. Use the link from your email '
                                  'while logged in with that email.')
        booking = guest.claim_trip(link, request.user)
        return Response({'status': 'added', 'booking_id': booking.id})
