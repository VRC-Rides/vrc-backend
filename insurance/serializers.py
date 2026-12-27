from rest_framework import serializers

from users.serializers import _check_file
from vrcrides.geo import currency_for_country

from .models import BookingInsurance, Claim, InsurancePolicy


class InsurancePolicySerializer(serializers.ModelSerializer):
    """An owner's own policy. The document is write-only (private download endpoint)."""

    document = serializers.FileField(write_only=True, required=False)
    has_document = serializers.SerializerMethodField()
    # Multipart forms treat a missing boolean as False; default to active instead.
    is_active = serializers.BooleanField(required=False, default=True)
    currency = serializers.SerializerMethodField()

    class Meta:
        model = InsurancePolicy
        fields = [
            'id', 'organization', 'vehicle', 'policy_number', 'provider_name', 'coverage_amount', 'currency',
            'active_from',
            'active_to', 'is_active', 'document', 'has_document', 'status', 'rejection_reason',
        ]
        read_only_fields = ['id', 'organization', 'status', 'rejection_reason']

    def get_has_document(self, obj):
        return bool(obj.document)

    def get_currency(self, obj):
        # The cover is in the money of the car's country (the garage's country for a whole-garage policy).
        country = obj.vehicle.country if obj.vehicle_id else (obj.organization.country if obj.organization_id else None)
        return currency_for_country(country)

    def validate_document(self, value):
        return _check_file(value)

    def validate(self, attrs):
        start = attrs.get('active_from', getattr(self.instance, 'active_from', None))
        end = attrs.get('active_to', getattr(self.instance, 'active_to', None))
        if start and end and end < start:
            raise serializers.ValidationError({'active_to': 'The end date must be after the start date.'})
        return attrs


class BookingInsuranceSerializer(serializers.ModelSerializer):
    proof_document = serializers.FileField(write_only=True, required=False)
    has_proof_document = serializers.SerializerMethodField()

    class Meta:
        model = BookingInsurance
        fields = [
            'id', 'booking', 'source', 'provider_name', 'policy_number', 'proof_document', 'has_proof_document',
            'status', 'rejection_reason', 'created_at',
        ]
        read_only_fields = ['id', 'booking', 'source', 'status', 'rejection_reason', 'created_at']

    def get_has_proof_document(self, obj):
        return bool(obj.proof_document)

    def validate_proof_document(self, value):
        return _check_file(value)


class ClaimSerializer(serializers.ModelSerializer):
    class Meta:
        model = Claim
        fields = '__all__'
        read_only_fields = ['id', 'filed_at']
