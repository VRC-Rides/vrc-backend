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
    can_decide = serializers.SerializerMethodField()
    status_text = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = DamageClaim
        fields = [
            'id', 'booking', 'description', 'amount_requested', 'currency', 'status', 'status_text', 'capture_amount',
            'decision_note', 'decided_at', 'created_at', 'photo_ids', 'photos', 'answer_due_at', 'renter_answer',
            'renter_answered_at', 'deposit_takeable', 'can_decide',
        ]
        read_only_fields = fields

    def get_photo_ids(self, obj):
        return [p.id for p in obj.photos.all()]

    def get_photos(self, obj):
        return [{'id': p.id, 'by': p.by} for p in obj.photos.all()]

    def get_deposit_takeable(self, obj):
        from .services import deposit_takeable

        return str(min(obj.amount_requested, deposit_takeable(obj.booking)))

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
