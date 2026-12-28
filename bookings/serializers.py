from rest_framework import serializers

from vrcrides.access import is_admin, owns_vehicle
from vrcrides.imaging import image_urls

from .models import BlockedDate, Booking, BookingEvent

RENTER_HIDDEN = ('commission_percent', 'commission_amount', 'owner_payout_amount')
CONFIRMED_STATES = (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS, Booking.Status.COMPLETED)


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
    is_guest = serializers.BooleanField(source='user.is_guest', read_only=True)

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
            'timezone_label', 'is_guest',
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
        """Exact address and pickup instructions: renter sees them only after confirmation."""
        viewer = self._viewer()
        role = self.get_viewer_role(obj)
        if role in ('owner', 'admin') or (role == 'renter' and obj.status in CONFIRMED_STATES):
            vehicle = obj.vehicle
            return {
                'address_line': vehicle.address_line,
                'city': vehicle.city,
                'state': vehicle.state,
                'postal_code': vehicle.postal_code,
                'instructions': vehicle.pickup_instructions,
            }
        return None if viewer else None

    def get_can_pay(self, obj):
        from django.utils import timezone

        viewer = self._viewer()
        return bool(
            viewer and obj.user_id == viewer.id and obj.status == Booking.Status.AWAITING_PAYMENT
            and (obj.expires_at is None or obj.expires_at > timezone.now())
        )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if self.get_viewer_role(instance) == 'renter':
            for key in RENTER_HIDDEN:
                data.pop(key, None)
        return data


class BookingCreateSerializer(serializers.Serializer):
    vehicle = serializers.IntegerField()
    package = serializers.IntegerField(required=False, allow_null=True)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    start_at = serializers.DateTimeField(required=False)
    end_at = serializers.DateTimeField(required=False)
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
