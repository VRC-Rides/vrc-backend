from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from vrcrides.geo import normalize_region
from vrcrides.storage import (
    ALLOWED_PHOTO_TYPES,
    DOCUMENT_PHOTO_MAX_SIDE,
    PRIVATE_PHOTO_MAX_SIDE,
    clean_photo,
    sniff_type,
    validate_private_upload,
)

from .models import DriverLicense, KYCProfile


def _check_file(file, **kwargs):
    """Validate a private upload; photos come back re-encoded without metadata (no GPS location)."""
    try:
        validate_private_upload(file, **kwargs)
        if file is not None and sniff_type(file) in ALLOWED_PHOTO_TYPES:
            max_side = PRIVATE_PHOTO_MAX_SIDE if kwargs.get('photos_only') else DOCUMENT_PHOTO_MAX_SIDE
            file = clean_photo(file, max_side=max_side)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(exc.messages[0]) from exc
    return file


def _mask(value: str) -> str:
    value = value or ''
    return ('•' * max(0, len(value) - 4)) + value[-4:]


class KYCProfileSerializer(serializers.ModelSerializer):
    """Owner verification. Files are write-only; downloads go through the private endpoint."""

    user_email = serializers.EmailField(source='user.email', read_only=True)
    document_number = serializers.CharField(write_only=True, max_length=100)
    document_number_masked = serializers.SerializerMethodField()
    id_document = serializers.FileField(write_only=True, required=False)
    ownership_document = serializers.FileField(write_only=True, required=False)
    has_id_document = serializers.SerializerMethodField()
    has_ownership_document = serializers.SerializerMethodField()

    class Meta:
        model = KYCProfile
        fields = [
            'id', 'user', 'user_email', 'legal_name', 'document_type', 'document_number', 'document_number_masked',
            'id_document', 'ownership_document', 'has_id_document', 'has_ownership_document', 'status',
            'rejection_reason', 'submission_count', 'submitted_at', 'resubmitted_at', 'reviewed_at',
        ]
        read_only_fields = [
            'id', 'user', 'user_email', 'status', 'rejection_reason', 'submission_count', 'submitted_at',
            'resubmitted_at', 'reviewed_at',
        ]

    def get_document_number_masked(self, obj):
        return _mask(obj.document_number)

    def get_has_id_document(self, obj):
        return bool(obj.id_document)

    def get_has_ownership_document(self, obj):
        return bool(obj.ownership_document)

    def validate_id_document(self, value):
        return _check_file(value)

    def validate_ownership_document(self, value):
        return _check_file(value)


class DriverLicenseSerializer(serializers.ModelSerializer):
    user_email = serializers.EmailField(source='user.contact_email', read_only=True)
    # The soonest deadline of the renter's held self-drive bookings (admin list order), or null.
    hold_deadline = serializers.DateTimeField(read_only=True, default=None)
    hold_timezone = serializers.SerializerMethodField()
    license_number = serializers.CharField(write_only=True, max_length=40)
    license_number_masked = serializers.CharField(source='masked_number', read_only=True)
    front_image = serializers.FileField(write_only=True, required=False)
    back_image = serializers.FileField(write_only=True, required=False)
    has_front_image = serializers.SerializerMethodField()
    warnings = serializers.SerializerMethodField()
    booking = serializers.SerializerMethodField()
    duplicate_accounts = serializers.SerializerMethodField()

    class Meta:
        model = DriverLicense
        fields = [
            'id', 'user', 'user_email', 'legal_name', 'license_number', 'license_number_masked', 'issuing_country',
            'issuing_region', 'expiry_date', 'date_of_birth', 'front_image', 'back_image', 'has_front_image',
            'status', 'rejection_reason', 'submission_count', 'submitted_at', 'resubmitted_at', 'reviewed_at',
            'hold_deadline', 'hold_timezone', 'warnings', 'booking', 'duplicate_accounts',
        ]
        read_only_fields = [
            'id', 'user', 'user_email', 'hold_deadline', 'status', 'rejection_reason', 'submission_count', 'submitted_at',
            'resubmitted_at', 'reviewed_at',
        ]

    def get_hold_timezone(self, obj):
        """The car's zone of the held booking whose deadline `hold_deadline` is, so admin reads it in car time."""
        held = obj.user.bookings.filter(status='held').select_related('vehicle').order_by('expires_at').first()
        return held.vehicle.timezone if held else None

    def get_has_front_image(self, obj):
        return bool(obj.front_image)

    @staticmethod
    def _next_booking(obj):
        return obj.user.bookings.filter(status__in=('awaiting_payment', 'held', 'confirmed', 'requested')).select_related(
            'vehicle').order_by('start_at').first()

    def get_booking(self, obj):
        """For admins: the soonest live booking this license is needed for (car and dates), or null."""
        from vrcrides.access import is_admin

        request = self.context.get('request')
        if not request or not is_admin(request.user):
            return None
        booking = self._next_booking(obj)
        if not booking:
            return None
        car = booking.vehicle
        return {'id': booking.id, 'status': booking.status, 'start_at': booking.start_at, 'end_at': booking.end_at,
                'timezone': car.timezone, 'vehicle': f'{car.year} {car.make} {car.model}'.strip()}

    def get_duplicate_accounts(self, obj):
        """For admins: other accounts holding the same license number, as links to those accounts."""
        from vrcrides.access import is_admin

        request = self.context.get('request')
        if not request or not is_admin(request.user) or not obj.license_number:
            return []
        others = DriverLicense.objects.exclude(user=obj.user).filter(
            license_number__iexact=obj.license_number).select_related('user')
        return [{'id': str(o.user_id), 'name': f'{o.user.first_name} {o.user.last_name}'.strip() or o.user.email,
                 'href': f'/admin/people/{o.user_id}'} for o in others]

    def get_warnings(self, obj):
        """For admins reviewing: expired, under the age a held booking needs, name differs from the account,
        the same license number on another account."""
        from django.utils import timezone

        from vrcrides.access import is_admin

        request = self.context.get('request')
        if not request or not is_admin(request.user):
            return []
        out = []
        today = timezone.localdate()
        if obj.expiry_date and obj.expiry_date < today:
            out.append('The license has expired.')
        booking = self._next_booking(obj)
        if booking and obj.date_of_birth and obj.age_on(booking.start_at.date()) < booking.vehicle.min_renter_age:
            out.append(f'Under {booking.vehicle.min_renter_age} on the pickup day of booking {booking.id}.')
        if booking and obj.expiry_date and obj.expiry_date < booking.end_at.date():
            out.append(f'The license expires before booking {booking.id} ends.')
        account = ' '.join(f'{obj.user.first_name} {obj.user.last_name}'.lower().split())
        legal = ' '.join((obj.legal_name or '').lower().split())
        if account and legal and account != legal and not (set(account.split()) <= set(legal.split())):
            out.append('The name on the license differs from the account name.')
        number = (obj.license_number or '').replace(' ', '').upper()
        if number and DriverLicense.objects.exclude(pk=obj.pk).filter(
                license_number__iexact=obj.license_number).exists():
            out.append('The same license number is on another account.')
        return out

    def validate_front_image(self, value):
        return _check_file(value)

    def validate_back_image(self, value):
        return _check_file(value)

    def validate(self, attrs):
        country = attrs.get('issuing_country', getattr(self.instance, 'issuing_country', '')).upper()
        if country not in ('US', 'CA'):
            raise serializers.ValidationError({'issuing_country': 'Licenses from the US or Canada only.'})
        attrs['issuing_country'] = country
        region = attrs.get('issuing_region', getattr(self.instance, 'issuing_region', ''))
        code = normalize_region(country, region)
        if not code:
            raise serializers.ValidationError({'issuing_region': 'Unknown issuing state or province.'})
        attrs['issuing_region'] = code
        dob = attrs.get('date_of_birth', getattr(self.instance, 'date_of_birth', None))
        today = timezone.now().date()
        if dob and (dob >= today or today.year - dob.year > 120):
            raise serializers.ValidationError({'date_of_birth': 'Enter a valid date of birth.'})
        expiry = attrs.get('expiry_date', getattr(self.instance, 'expiry_date', None))
        if expiry and expiry < today:
            raise serializers.ValidationError({'expiry_date': 'This license has expired.'})
        return attrs


class ReviewDecisionSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=2000)
