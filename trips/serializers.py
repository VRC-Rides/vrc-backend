from rest_framework import serializers

from users.serializers import _check_file

from .models import DamageClaim, Review, TripCheck, TripPhoto


def _validate_photos(files):
    if len(files) > 20:
        raise serializers.ValidationError('Up to 20 photos.')
    return [_check_file(f, photos_only=True) for f in files]


class TripCheckSerializer(serializers.ModelSerializer):
    photo_ids = serializers.SerializerMethodField()
    photos = serializers.SerializerMethodField()

    class Meta:
        model = TripCheck
        fields = ['id', 'booking', 'kind', 'party', 'odometer', 'fuel_level', 'notes', 'photo_ids', 'photos',
                  'confirms_other', 'original_odometer', 'correction_note', 'corrected_at', 'difference_accepted_at',
                  'created_at']
        read_only_fields = fields

    def get_photo_ids(self, obj):
        return [p.id for p in obj.photos.all()]

    def get_photos(self, obj):
        return [{'id': p.id, 'kind': p.kind} for p in obj.photos.all()]


class TripCheckInputSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=TripCheck.Kind.choices)
    odometer = serializers.IntegerField(min_value=0, required=False)
    fuel_level = serializers.IntegerField(min_value=0, max_value=100, required=False)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    photos = serializers.ListField(child=serializers.FileField(), required=False)
    photo_kinds = serializers.ListField(child=serializers.ChoiceField(choices=TripPhoto.Kind.choices),
                                        required=False)
    confirm = serializers.BooleanField(required=False, default=False)
    early_return_ok = serializers.BooleanField(required=False, default=False)

    def validate_photos(self, value):
        return _validate_photos(value)


class ReadingCorrectionSerializer(serializers.Serializer):
    odometer = serializers.IntegerField(min_value=0)
    note = serializers.CharField(max_length=500)


class DamageClaimSerializer(serializers.ModelSerializer):
    photo_ids = serializers.SerializerMethodField()
    photos = serializers.SerializerMethodField()
    currency = serializers.CharField(source='booking.currency', read_only=True)
    deposit_takeable = serializers.SerializerMethodField()
    outcomes = serializers.SerializerMethodField()
    transfer_status = serializers.SerializerMethodField()
    transfer_text = serializers.SerializerMethodField()
    can_decide = serializers.SerializerMethodField()
    status_text = serializers.CharField(source='get_status_display', read_only=True)
    answer_due_text = serializers.SerializerMethodField()
    case = serializers.SerializerMethodField()
    timezone = serializers.SerializerMethodField()

    class Meta:
        model = DamageClaim
        fields = [
            'id', 'booking', 'description', 'amount_requested', 'currency', 'status', 'status_text', 'capture_amount',
            'decision_note', 'decided_at', 'created_at', 'photo_ids', 'photos', 'answer_due_at', 'renter_answer',
            'renter_answered_at', 'deposit_takeable', 'outcomes', 'transfer_status', 'transfer_text', 'can_decide', 'answer_due_text', 'case',
            'timezone',
        ]
        read_only_fields = fields

    def get_timezone(self, obj):
        """The car's own zone: every time on a claim reads in it, zone named."""
        booking = obj.booking
        return booking.vehicle.timezone or booking.timezone or 'UTC'

    def get_photo_ids(self, obj):
        return [p.id for p in obj.photos.all()]

    def get_photos(self, obj):
        return [{'id': p.id, 'by': p.by} for p in obj.photos.all()]

    def get_transfer_status(self, obj):
        transfer = getattr(obj, 'transfer', None)
        return transfer.status if transfer else ''

    def get_transfer_text(self, obj):
        from payments.money import transfer_text

        transfer = getattr(obj, 'transfer', None)
        return transfer_text(transfer) if transfer else ''

    def get_outcomes(self, obj):
        """The decisions an admin may take: never an approval that would take $0."""
        from .services import deposit_takeable

        if obj.status != obj.Status.OPEN:
            return []
        return ['full', 'part', 'reject'] if min(obj.amount_requested, deposit_takeable(obj.booking)) > 0 else ['reject']

    def get_deposit_takeable(self, obj):
        from .services import deposit_takeable

        return str(min(obj.amount_requested, deposit_takeable(obj.booking)))

    def get_answer_due_text(self, obj):
        from bookings.services import local_time_text

        return local_time_text(obj.booking.vehicle, obj.answer_due_at) if obj.answer_due_at else ''

    def get_case(self, obj):
        """Everything an admin needs on one page. Only for admins opening one claim."""
        from bookings.services import local_time_text
        from vrcrides.access import is_admin

        request = self.context.get('request')
        view = self.context.get('view')
        if not request or not is_admin(request.user) or getattr(view, 'action', '') != 'retrieve':
            return None
        booking = obj.booking
        vehicle = booking.vehicle
        owner = vehicle.organization.owner if getattr(vehicle, 'organization', None) else None

        def person(user):
            if user is None:
                return None
            return {'id': user.id, 'name': f'{user.first_name} {user.last_name}'.strip() or user.email, 'email': user.email}

        deposit = getattr(booking, 'deposit', None)
        checks = {}
        for check in booking.checks.prefetch_related('photos').order_by('created_at'):
            checks.setdefault(check.kind, {})[check.party] = {
                'odometer': check.odometer, 'fuel_level': check.fuel_level, 'confirms_other': check.confirms_other,
                'original_odometer': check.original_odometer, 'correction_note': check.correction_note,
                'created_at': check.created_at, 'photos': [{'id': p.id, 'kind': p.kind} for p in check.photos.all()]}
        conversation = booking.conversations.first() if hasattr(booking, 'conversations') else None
        messages = []
        if conversation is not None:
            messages = [{'sender': m.sender_id, 'sender_role': 'renter' if m.sender_id == booking.user_id else
                         'owner' if owner and m.sender_id == owner.id else 'support', 'body': m.body,
                         'created_at': m.created_at} for m in conversation.messages.all()]
        return {
            'booking': {'id': booking.id,
                        'status': booking.status, 'start_text': local_time_text(vehicle, booking.start_at),
                        'end_text': local_time_text(vehicle, booking.end_at)},
            'car': {'id': vehicle.id, 'name': vehicle.name},
            'renter': person(booking.user), 'owner': person(owner),
            'deposit': None if deposit is None else {
                'amount': str(deposit.amount), 'status': deposit.status, 'status_text': deposit.get_status_display(),
                'captured_amount': str(deposit.captured_amount), 'released': deposit.is_released,
                'release_after': deposit.release_after, 'last_error': deposit.last_error},
            'checks': {'pickup': checks.get('check_in', {}), 'return': checks.get('check_out', {})},
            'messages': messages,
        }

    def get_can_decide(self, obj):
        from .services import can_decide

        return obj.status == DamageClaim.Status.OPEN and can_decide(obj)


class DamageClaimInputSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=4000)
    amount_requested = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    photos = serializers.ListField(child=serializers.FileField(), required=False)

    def validate_photos(self, value):
        return _validate_photos(value)


class DamageAnswerSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=4000)
    photos = serializers.ListField(child=serializers.FileField(), required=False)

    def validate_photos(self, value):
        return _validate_photos(value)


class DamageDecisionSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=[('full', 'Approve in full'), ('part', 'Approve in part'),
                                               ('reject', 'Reject')])
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    reason = serializers.CharField(max_length=2000)


class ReviewSerializer(serializers.ModelSerializer):
    author_name = serializers.SerializerMethodField()
    vehicle_name = serializers.CharField(source='booking.vehicle.name', read_only=True)

    class Meta:
        model = Review
        fields = ['id', 'booking', 'direction', 'rating', 'comment', 'author_name', 'vehicle_name', 'created_at']
        read_only_fields = fields

    def get_author_name(self, obj):
        # First name and last initial only.
        first = (obj.author.first_name or '').strip()
        last = (obj.author.last_name or '').strip()
        return f'{first} {last[:1]}.'.strip() if first else 'Member'


class ReviewInputSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(required=False, allow_blank=True, max_length=2000)
