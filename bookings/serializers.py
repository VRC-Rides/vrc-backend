from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from vrcrides.access import is_admin, owns_vehicle
from vrcrides.imaging import image_urls

from .models import BlockedDate, Booking, BookingEvent

RENTER_HIDDEN = ('commission_percent', 'commission_amount', 'owner_payout_amount')
CONFIRMED_STATES = (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS, Booking.Status.COMPLETED)


def timedelta_minutes(minutes):
    from datetime import timedelta

    return timedelta(minutes=minutes)


class BookingSerializer(serializers.ModelSerializer):
    user_email = serializers.SerializerMethodField()
    city = serializers.CharField(source='vehicle.city', read_only=True)
    vehicle_name = serializers.CharField(source='vehicle.name', read_only=True)
    vehicle_image = serializers.SerializerMethodField()
    renter_name = serializers.CharField(source='user.display_name', read_only=True)
    viewer_role = serializers.SerializerMethodField()
    pickup = serializers.SerializerMethodField()
    can_pay = serializers.SerializerMethodField()
    awaiting = serializers.SerializerMethodField()
    can_accept = serializers.SerializerMethodField()
    hold_text = serializers.SerializerMethodField()
    pickup_text = serializers.SerializerMethodField()
    return_text = serializers.SerializerMethodField()
    timezone_label = serializers.SerializerMethodField()
    approved_by = serializers.SerializerMethodField()
    deposit_state = serializers.SerializerMethodField()
    deposit_text = serializers.SerializerMethodField()
    test_payments = serializers.SerializerMethodField()
    outcome_text = serializers.SerializerMethodField()
    money_state = serializers.SerializerMethodField()
    expires_text = serializers.SerializerMethodField()
    renter_profile = serializers.SerializerMethodField()
    start_time_text = serializers.SerializerMethodField()
    end_time_text = serializers.SerializerMethodField()
    is_guest = serializers.BooleanField(source='user.is_guest', read_only=True)
    trip_steps = serializers.SerializerMethodField()
    claim = serializers.SerializerMethodField()
    can_open_claim = serializers.SerializerMethodField()
    deposit_missing_at_pickup = serializers.SerializerMethodField()
    late_pickup_text = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = [
            'id', 'user', 'user_email', 'renter_name', 'vehicle', 'vehicle_name', 'vehicle_image', 'city',
            'package', 'start_at', 'end_at', 'status', 'timezone',
            'currency', 'days', 'daily_rate', 'weekend_rate', 'subtotal', 'addon_amount', 'service_fee',
            'service_fee_percent', 'tax_amount', 'tax_percent', 'total_amount', 'deposit_amount',
            'commission_percent', 'commission_amount', 'owner_payout_amount',
            'cancellation_policy', 'instant_book', 'expires_at', 'accepted_at', 'confirmed_at', 'started_at',
            'completed_at', 'cancelled_at', 'cancelled_by', 'cancellation_reason', 'refund_amount',
            'renter_message', 'created_at', 'viewer_role', 'pickup', 'can_pay',
            'owner_approved_at', 'held_at', 'awaiting', 'can_accept', 'hold_text', 'pickup_text', 'return_text',
            'timezone_label', 'is_guest', 'approved_by', 'deposit_state', 'deposit_text', 'test_payments', 'outcome_text', 'money_state', 'expires_text', 'renter_profile', 'start_time_text',
            'end_time_text', 'trip_steps', 'claim', 'can_open_claim', 'deposit_missing_at_pickup',
            'late_pickup_text',
        ]
        read_only_fields = fields

    def _viewer(self):
        return self.context.get('viewer') or getattr(self.context.get('request'), 'user', None)

    def get_user_email(self, obj):
        viewer = self._viewer()
        # The renter's email is shared with the owner only once the booking is confirmed.
        if viewer and (obj.user_id == viewer.id or is_admin(viewer)):
            return obj.user.contact_email
        if viewer and owns_vehicle(viewer, obj.vehicle) and obj.status in CONFIRMED_STATES:
            return obj.user.contact_email
        return None

    def get_awaiting(self, obj):
        if obj.status != Booking.Status.HELD:
            return []
        from trips.eligibility import awaiting

        return awaiting(obj)

    def get_can_accept(self, obj):
        viewer = self._viewer()
        if not viewer or not (owns_vehicle(viewer, obj.vehicle) or is_admin(viewer)):
            return False
        if obj.status == Booking.Status.REQUESTED:
            return True
        return obj.status == Booking.Status.HELD and obj.owner_approved_at is None

    def get_hold_text(self, obj):
        from payments.services import hold_text

        return hold_text(obj)

    def get_pickup_text(self, obj):
        from .services import local_time_text

        return local_time_text(obj.vehicle, obj.start_at)

    def get_return_text(self, obj):
        from .services import local_time_text

        return local_time_text(obj.vehicle, obj.end_at)

    def get_timezone_label(self, obj):
        from vrcrides.timezones import timezone_label

        return timezone_label(obj.vehicle.timezone or obj.timezone)

    def get_vehicle_image(self, obj):
        image = obj.vehicle.images.first()
        if not image:
            return None
        request = self.context.get('request')

        def build(name):
            url = image.image.storage.url(name)
            return request.build_absolute_uri(url) if request else url

        return image_urls(image.image, image.versions, build)['thumb']  # a trip row shows a small photo

    def get_viewer_role(self, obj):
        viewer = self._viewer()
        if not viewer:
            return None
        if obj.user_id == viewer.id:
            return 'renter'
        if owns_vehicle(viewer, obj.vehicle):
            return 'owner'
        if is_admin(viewer):
            return 'admin'
        return None

    def get_pickup(self, obj):
        """Exact address, map link, pickup notes and the owner's contact: the renter (or guest) sees them only while
        the booking is confirmed, under way or done, never before and never after canceling. Owners and admins
        always."""
        role = self.get_viewer_role(obj)
        if not (role in ('owner', 'admin') or (role == 'renter' and obj.status in CONFIRMED_STATES)):
            return None
        from urllib.parse import quote_plus

        vehicle = obj.vehicle
        address = ', '.join(p for p in (vehicle.address_line, vehicle.city, vehicle.state, vehicle.postal_code) if p)
        owner = vehicle.organization.owner if vehicle.organization_id else None
        return {
            'address_line': vehicle.address_line,
            'city': vehicle.city,
            'state': vehicle.state,
            'postal_code': vehicle.postal_code,
            'instructions': vehicle.pickup_instructions,
            'address': address,
            'map_url': f'https://www.google.com/maps/search/?api=1&query={quote_plus(address)}' if address else '',
            'notes': vehicle.pickup_instructions,
            'owner_name': owner.display_name if owner else '',
            'owner_phone': (owner.phone_number or '') if owner else '',
        }

    def get_approved_by(self, obj):
        """'owner' only when an owner accepted; 'instant' for instant-book cars; None before."""
        if obj.owner_approved_at is None:
            return None
        return 'instant' if obj.instant_book and obj.accepted_at is None else 'owner'

    def _deposit(self, obj):
        from payments.models import Deposit

        try:
            return obj.deposit
        except Deposit.DoesNotExist:
            return None

    def get_deposit_state(self, obj):
        return self._deposit_state_text(obj)[0]

    def get_deposit_text(self, obj):
        return self._deposit_state_text(obj)[1]

    def _deposit_state_text(self, obj):
        from django.conf import settings

        from notifications.emails import money_text
        from payments.models import Deposit

        ended = (Booking.Status.CANCELLED, Booking.Status.DECLINED, Booking.Status.EXPIRED)
        amount = obj.deposit_amount or 0
        if not amount:
            return 'none', 'No deposit is held for this car.'
        text = money_text(obj.currency, amount)
        lead = settings.DEPOSIT_AUTH_LEAD_HOURS
        deposit = self._deposit(obj)
        # The renter reads "your card"; the owner and admins read about the renter's.
        mine = self.get_viewer_role(obj) in (None, 'renter')
        card = 'your card' if mine else "the renter's card"
        bank = 'Your bank' if mine else "The renter's bank"
        when = self._hold_date(obj)
        if deposit is None:
            if obj.status in ended:
                return 'none', 'No deposit is held.'
            return 'will_hold', self._will_hold_text(obj, text, card, when, lead)
        status = deposit.status
        if status == Deposit.Status.AUTHORIZED:
            from trips.models import DamageClaim

            if DamageClaim.objects.filter(booking=obj, status=DamageClaim.Status.OPEN).exists():
                return 'held', (f'The {text} deposit is held on {card} until our team decides the damage claim. '
                                'Only up to this amount can be taken through VRC Rides.')
            return 'held', f'The {text} deposit is held on {card}. We release it after the car is returned.'
        if status == Deposit.Status.CAPTURED:
            return 'captured', (f'{money_text(obj.currency, deposit.captured_amount)} of the {text} deposit was charged '
                                f'after a damage claim. The rest was released.')
        if status == Deposit.Status.RELEASED:
            return 'released', f'The {text} deposit was released. {bank} may take a few days to show it.'
        if obj.status in ended or status == Deposit.Status.CANCELED:
            return 'none', 'No deposit is held.'
        if status == Deposit.Status.FAILED:
            if mine:
                return 'failed', (f'We could not hold the {text} deposit on your card. Add another card before '
                                  'pickup: the trip cannot start without the deposit hold.')
            return 'failed', (f'We could not hold the {text} deposit on the renter\'s card. Do not hand over the car '
                              'until the hold is in place. We asked the renter for another card.')
        if deposit.authorize_after and deposit.authorize_after <= timezone.now():
            return 'will_hold', f'We are placing the {text} deposit hold on {card} now.'
        return 'will_hold', self._will_hold_text(obj, text, card, when, lead)

    def _will_hold_text(self, obj, text, card, when, lead) -> str:
        """A pickup closer than the lead time has no future hold date: the hold is placed now."""
        tail = 'and release it after the car is returned. It is not charged unless there is damage.'
        if obj.start_at - timedelta(hours=lead) <= timezone.now():
            return f'We are holding the {text} deposit on {card} now, {tail}'
        return f'We will hold the {text} deposit on {card} on {when} ({lead} hours before pickup) {tail}'

    def _hold_date(self, obj):
        from datetime import timedelta

        from django.conf import settings

        from .services import local_time_text

        return local_time_text(obj.vehicle, obj.start_at - timedelta(hours=settings.DEPOSIT_AUTH_LEAD_HOURS))

    def _check_data(self, check):
        if check is None:
            return None
        return {'id': check.id, 'odometer': check.odometer, 'fuel_level': check.fuel_level,
                'confirms_other': check.confirms_other, 'original_odometer': check.original_odometer,
                'correction_note': check.correction_note, 'difference_accepted': bool(check.difference_accepted_at),
                'created_at': check.created_at, 'photos': [{'id': p.id, 'kind': p.kind} for p in check.photos.all()]}

    def _end_reason(self, obj) -> str:
        event = obj.events.filter(to_status=obj.status).order_by('-id').first()
        reason = (getattr(event, 'reason', '') or obj.cancellation_reason or '').strip()
        return '' if reason.lower().rstrip('.') in ('declined by the owner', 'canceled by the renter',
                                                    'not approved in time') else reason

    def get_outcome_text(self, obj):
        """One plain sentence for a booking that ended, worded for the person reading it."""
        role = self.get_viewer_role(obj)
        S = Booking.Status
        if obj.status not in (S.DECLINED, S.CANCELLED, S.EXPIRED):
            return ''
        reason = self._end_reason(obj)
        said = f' Reason: {reason.rstrip(".")}.' if reason else ''
        paid = obj.payments.filter(status__in=('succeeded', 'refunded')).exists()
        if obj.status == S.DECLINED:
            if role == 'owner':
                return f'You declined this request.{said} The renter was not charged.'
            return (f'The owner did not approve this booking.{said} You were not charged: the hold on your card '
                    'is released (your bank may take a few days to show it).')
        if obj.status == S.EXPIRED:
            return ('This request was not answered in time. Nothing was charged.' if role != 'owner'
                    else 'This request expired before it was answered. The dates are free again.')
        who = {'renter': 'the renter', 'owner': 'the owner', 'admin': 'VRC Rides'}.get(obj.cancelled_by or '', '')
        # The person who canceled reads "You canceled"; the other side reads who did.
        ended = ('You canceled this booking.' if obj.cancelled_by and obj.cancelled_by == role else
                 f'This booking was canceled{" by " + who if who else ""}.')
        from payments.money import refunded

        refund = refunded(obj)
        if role == 'owner':
            return f'{ended}{said} No payout for this booking.' if not paid or refund >= obj.total_amount else \
                f'{ended}{said} See Earnings for what is still paid out.'
        if not paid:
            return f'{ended}{said} You were not charged.'
        return f'{ended}{said} Refund: {self._money(obj, refund)} to your original payment method.'

    @staticmethod
    def _money(obj, amount) -> str:
        from notifications.emails import money_text

        return money_text(obj.currency, amount)

    def get_money_state(self, obj):
        """due: amounts still to pay or to be paid out; ended: show what happened, never "You pay" or "Your payout"."""
        S = Booking.Status
        return 'ended' if obj.status in (S.DECLINED, S.CANCELLED, S.EXPIRED) else 'due'

    def get_expires_text(self, obj):
        """The answer or payment deadline with the car's time zone, the same text the emails use."""
        from .services import local_time_text

        if not obj.expires_at or obj.status not in (Booking.Status.REQUESTED, Booking.Status.HELD,
                                                    Booking.Status.AWAITING_PAYMENT):
            return ''
        return local_time_text(obj.vehicle, obj.expires_at)

    def get_renter_profile(self, obj):
        """What the owner may know before answering: first name, license approved, past trips, rating.
        Never the license itself, the email, the phone or the address."""
        if self.get_viewer_role(obj) not in ('owner', 'admin'):
            return None
        from trips.services import rating_summary
        from users.models import DriverLicense

        renter = obj.user
        lic = DriverLicense.objects.filter(user=renter).only('status').first()
        avg, count = rating_summary(renter)
        return {'first_name': renter.first_name or 'Guest', 'is_guest': renter.is_guest,
                'license_approved': bool(lic and lic.status == 'approved'),
                'past_trips': Booking.objects.filter(user=renter, status=Booking.Status.COMPLETED).count(),
                'rating': avg, 'reviews': count, 'member_since': renter.created_at.year}

    def get_test_payments(self, obj):
        """QA without Stripe keys: cards are test buttons (approve or decline), never real."""
        from payments.services import test_payments_active

        return test_payments_active()

    def get_late_pickup_text(self, obj):
        """Renter (and guest) only: pickup is close, so the deposit is held now and a cancellation returns part."""
        from .policy import late_pickup_text

        if self.get_viewer_role(obj) not in (None, 'renter'):
            return ''
        if obj.status not in (Booking.Status.REQUESTED, Booking.Status.HELD, Booking.Status.AWAITING_PAYMENT,
                              Booking.Status.CREATED, Booking.Status.CONFIRMED):
            return ''
        return late_pickup_text(policy=obj.cancellation_policy, start_at=obj.start_at, currency=obj.currency,
                                deposit=obj.deposit_amount or 0)

    def _deposit_note(self, obj, state) -> str:
        """Pickup step, deposit still missing: when we hold it. Empty when the hold failed (the trip then cannot start)."""
        from payments.models import Deposit

        if 'deposit' not in state['missing']:
            return ''
        deposit = self._deposit(obj)
        if deposit is not None and deposit.status == Deposit.Status.FAILED:
            return ''
        due = deposit.authorize_after if deposit is not None and deposit.authorize_after else None
        due = due or obj.start_at - timedelta(hours=settings.DEPOSIT_AUTH_LEAD_HOURS)
        if due <= timezone.now():
            return 'We are placing the deposit hold now.'
        return f'We hold the deposit on {self._hold_date(obj)}.'

    def get_trip_steps(self, obj):
        """Pickup and return: who recorded what, whether the readings differ and what is still missing."""
        from django.conf import settings

        from trips.models import TripCheck
        from trips.services import pickup_opens_at, step_state

        from .services import local_time_text

        if obj.status not in CONFIRMED_STATES and obj.status != Booking.Status.CANCELLED:
            return None
        out = {}
        for key, kind in (('pickup', TripCheck.Kind.CHECK_IN), ('return', TripCheck.Kind.CHECK_OUT)):
            state = step_state(obj, kind)
            out[key] = {'renter': self._check_data(state['renter']), 'owner': self._check_data(state['owner']),
                        'differ': state['differ'], 'missing': state['missing']}
        opens = pickup_opens_at(obj)
        out['pickup']['opens_at'] = opens
        out['pickup']['deposit_note'] = self._deposit_note(obj, step_state(obj, TripCheck.Kind.CHECK_IN))
        out['pickup']['opens_text'] = local_time_text(obj.vehicle, opens)
        out['pickup']['open'] = obj.status == Booking.Status.CONFIRMED and timezone.now() >= opens
        out['return']['open'] = obj.status == Booking.Status.IN_PROGRESS
        out['return']['early'] = (obj.status == Booking.Status.IN_PROGRESS and obj.end_at - timezone.now()
                                  > timedelta_minutes(settings.EARLY_RETURN_MINUTES))
        out['photos_needed'] = {'car': settings.TRIP_CAR_PHOTOS_MIN, 'odometer': settings.TRIP_ODOMETER_PHOTOS_MIN}
        return out

    def get_claim(self, obj):
        from trips.models import DamageClaim
        from trips.serializers import DamageClaimSerializer

        if self.get_viewer_role(obj) not in ('renter', 'owner', 'admin'):
            return None
        claim = DamageClaim.objects.filter(booking=obj).prefetch_related('photos').order_by('-id').first()
        return DamageClaimSerializer(claim).data if claim else None

    def get_can_open_claim(self, obj):
        from trips.models import DamageClaim
        from trips.services import claim_window_ends

        if self.get_viewer_role(obj) != 'owner' or obj.status != Booking.Status.COMPLETED:
            return False
        if DamageClaim.objects.filter(booking=obj).exists():
            return False  # one claim per trip; only VRC Rides can reopen a decided one
        return timezone.now() <= claim_window_ends(obj)

    def get_deposit_missing_at_pickup(self, obj):
        from payments.services import deposit_missing_at_pickup

        return self.get_viewer_role(obj) in ('owner', 'admin') and deposit_missing_at_pickup(obj)

    def _clock(self, obj, moment):
        from .availability import tz_of

        local = moment.astimezone(tz_of(obj.vehicle))
        return f'{local.hour % 12 or 12}:{local.minute:02d} {"AM" if local.hour < 12 else "PM"}'

    def get_start_time_text(self, obj):
        return self._clock(obj, obj.start_at)

    def get_end_time_text(self, obj):
        return self._clock(obj, obj.end_at)

    def get_can_pay(self, obj):
        from django.utils import timezone

        viewer = self._viewer()
        return bool(
            viewer and obj.user_id == viewer.id and obj.status == Booking.Status.AWAITING_PAYMENT
            and (obj.expires_at is None or obj.expires_at > timezone.now())
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        role = self.get_viewer_role(instance)
        if 'refund_amount' in data:
            from payments.money import refunded

            data['refund_amount'] = str(refunded(instance))
        if role == 'renter':
            for key in RENTER_HIDDEN:
                data.pop(key, None)
        elif role in ('owner', 'admin'):
            from payments.money import as_text, booking_split

            # Commission and payout after refunds: the same numbers the Overview, emails and payout use.
            split = booking_split(instance)
            data['commission_amount'] = str(split['commission'])
            data['owner_payout_amount'] = str(split['owner_share'])
            data['money'] = as_text(split)
        return data


class BookingCreateSerializer(serializers.Serializer):
    vehicle = serializers.IntegerField()
    package = serializers.IntegerField(required=False, allow_null=True)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    start_at = serializers.DateTimeField(required=False)
    end_at = serializers.DateTimeField(required=False)
    start_time = serializers.CharField(required=False, allow_blank=True, max_length=5)
    end_time = serializers.CharField(required=False, allow_blank=True, max_length=5)
    message = serializers.CharField(required=False, allow_blank=True, max_length=2000)

    def validate(self, attrs):
        has_dates = attrs.get('start_date') and attrs.get('end_date')
        has_times = attrs.get('start_at') and attrs.get('end_at')
        if not (has_dates or has_times):
            raise serializers.ValidationError('Provide start_date and end_date (or start_at and end_at).')
        return attrs


class BookingEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = BookingEvent
        fields = ['id', 'from_status', 'to_status', 'actor_role', 'reason', 'created_at']


class BlockedDateSerializer(serializers.ModelSerializer):
    class Meta:
        model = BlockedDate
        fields = ['id', 'vehicle', 'start_date', 'end_date', 'reason', 'created_at']
        read_only_fields = ['id', 'vehicle', 'created_at']

    def validate(self, attrs):
        if attrs['end_date'] < attrs['start_date']:
            raise serializers.ValidationError('End date must be on or after start date.')
        return attrs
