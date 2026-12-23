from rest_framework import serializers

from users.serializers import _check_file

from .models import DamageClaim, Review, TripCheck


def _validate_photos(files):
    if len(files) > 20:
        raise serializers.ValidationError('Up to 20 photos.')
    for f in files:
        _check_file(f, photos_only=True)
    return files


class TripCheckSerializer(serializers.ModelSerializer):
    photo_ids = serializers.SerializerMethodField()

    class Meta:
        model = TripCheck
        fields = ['id', 'booking', 'kind', 'party', 'odometer', 'fuel_level', 'notes', 'photo_ids', 'created_at']
        read_only_fields = ['id', 'booking', 'party', 'photo_ids', 'created_at']

    def get_photo_ids(self, obj):
        return [p.id for p in obj.photos.all()]


class TripCheckInputSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=TripCheck.Kind.choices)
    odometer = serializers.IntegerField(min_value=0)
    fuel_level = serializers.IntegerField(min_value=0, max_value=100)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    photos = serializers.ListField(child=serializers.FileField(), required=False)

    def validate_photos(self, value):
        return _validate_photos(value)


class DamageClaimSerializer(serializers.ModelSerializer):
    photo_ids = serializers.SerializerMethodField()
    currency = serializers.CharField(source='booking.currency', read_only=True)

    class Meta:
        model = DamageClaim
        fields = [
            'id', 'booking', 'description', 'amount_requested', 'currency', 'status', 'capture_amount',
            'decision_note', 'decided_at', 'created_at', 'photo_ids',
        ]
        read_only_fields = fields

    def get_photo_ids(self, obj):
        return [p.id for p in obj.photos.all()]


class DamageClaimInputSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=4000)
    amount_requested = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    photos = serializers.ListField(child=serializers.FileField(), required=False)

    def validate_photos(self, value):
        return _validate_photos(value)


class DamageDecisionSerializer(serializers.Serializer):
    approve = serializers.BooleanField()
    capture_amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=2000)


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
