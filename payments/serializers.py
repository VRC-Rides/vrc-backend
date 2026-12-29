from rest_framework import serializers

from .models import Deposit, Dispute, Payment, Refund


OWNER_ONLY_FIELDS = (
    'commission_amount', 'host_payout_amount', 'payout_status', 'payout_reference', 'payout_attempts',
    'payout_last_error', 'payout_due_at', 'payout_hold', 'payout_hold_reason', 'transfer_amount',
    'transfer_currency', 'transfer_reversed_amount', 'settlement_currency', 'settlement_amount', 'exchange_rate',
    'payout', 'split',
)
ADMIN_ONLY_FIELDS = ('idempotency_key', 'payment_method_id', 'charge_id', 'payout_started_at')


class PaymentSerializer(serializers.ModelSerializer):
    # Transient gateway data the client needs to complete the charge (Stripe
    # client_secret). Populated on create/resume only; null on list/retrieve.
    provider_data = serializers.SerializerMethodField()
    # What the payment was for, so lists can name the car and dates instead of "#14".
    vehicle_name = serializers.CharField(source='booking.vehicle.name', read_only=True)
    trip_start = serializers.DateTimeField(source='booking.start_at', read_only=True)
    trip_end = serializers.DateTimeField(source='booking.end_at', read_only=True)
    payout = serializers.SerializerMethodField()
    split = serializers.SerializerMethodField()
    status_text = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = [
            'id', 'customer', 'organization', 'booking', 'amount', 'currency', 'status', 'gateway',
            'transaction_id', 'idempotency_key', 'commission_amount', 'host_payout_amount', 'refunded_amount',
            'charge_id', 'payment_method_id', 'settlement_currency', 'settlement_amount', 'exchange_rate',
            'payout_status', 'payout_reference', 'payout_attempts', 'payout_last_error', 'payout_due_at',
            'payout_hold', 'payout_hold_reason', 'payout_started_at', 'transfer_amount', 'transfer_currency',
            'transfer_reversed_amount', 'dispute_status', 'created_at', 'updated_at', 'provider_data', 'vehicle_name', 'trip_start', 'trip_end',
            'payout', 'split', 'status_text',
        ]
        read_only_fields = fields

    def get_split(self, obj):
        from .money import as_text, payment_split

        return as_text(payment_split(obj))

    def get_status_text(self, obj):
        """Plain status: a card hold that is not charged is "Held", never "Paid"."""
        if obj.status == Payment.Status.AUTHORIZED:
            return 'Held'
        if obj.status in (Payment.Status.SUCCEEDED, Payment.Status.SUCCESS):
            return 'Paid, part refunded' if obj.refunded_amount and obj.refunded_amount > 0 else 'Paid'
        if obj.status == Payment.Status.REFUNDED:
            return 'Refunded'
        if obj.status == Payment.Status.CANCELED:
            return 'Hold released'
        return {'pending': 'Not paid yet', 'failed': 'Failed'}.get(obj.status, obj.status.replace('_', ' ').capitalize())

    def get_payout(self, obj):
        from .payout_view import payout_view

        return payout_view(obj)

    def get_provider_data(self, obj):
        return getattr(obj, '_provider_data', None)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        viewer = self.context.get('viewer')
        if viewer is None:
            return data
        from vrcrides.access import is_admin, is_org_member

        if is_admin(viewer):
            return data
        for key in ADMIN_ONLY_FIELDS:
            data.pop(key, None)
        if not is_org_member(viewer, instance.organization_id):
            for key in OWNER_ONLY_FIELDS:
                data.pop(key, None)
        return data


class PaymentCreateSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()


class RefundSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, min_value=0)
    note = serializers.CharField(required=False, allow_blank=True, max_length=1000)


class DepositSerializer(serializers.ModelSerializer):
    class Meta:
        model = Deposit
        fields = [
            'id', 'booking', 'amount', 'currency', 'status', 'authorized_at', 'authorize_after', 'release_after',
            'captured_amount', 'last_error', 'is_released', 'created_at',
        ]
        read_only_fields = fields


class OrganizationPaymentSettingsSerializer(serializers.ModelSerializer):
    payouts_ready = serializers.BooleanField(read_only=True)
    onboarding_status = serializers.CharField(read_only=True)
    requirements_due = serializers.JSONField(source='stripe_requirements_due', read_only=True)
    status_checked_at = serializers.DateTimeField(source='stripe_status_checked_at', read_only=True)

    """Read-only on most fields; razorpay_account_id is writable via PATCH for
    hosts that complete Razorpay onboarding out-of-band."""

    class Meta:
        from .models import OrganizationPaymentSettings as _OPS

        model = _OPS
        fields = [
            "id",
            "organization",
            "stripe_account_id",
            "stripe_charges_enabled",
            "stripe_payouts_enabled",
            "stripe_details_submitted",
            "stripe_transfers_active",
            "stripe_account_country",
            "last_payout_failure",
            "preferred_currency",
            "payouts_ready",
            "onboarding_status",
            "stripe_requirements_status",
            "requirements_due",
            "status_checked_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "organization",
            "stripe_account_id",
            "stripe_charges_enabled",
            "stripe_payouts_enabled",
            "stripe_details_submitted",
            "stripe_transfers_active",
            "updated_at",
        ]


class StripeConnectStartSerializer(serializers.Serializer):
    """Input for POST /api/org-payouts/{id}/connect_onboarding/."""
    return_url = serializers.URLField()
    refresh_url = serializers.URLField()


class RazorpayAccountSerializer(serializers.Serializer):
    """Input for POST /api/org-payouts/{id}/razorpay_account/."""
    razorpay_account_id = serializers.CharField(max_length=120)


class RefundRecordSerializer(serializers.ModelSerializer):
    booking_id = serializers.IntegerField(source='payment.booking_id', read_only=True)

    class Meta:
        model = Refund
        fields = '__all__'
        read_only_fields = [f.name for f in Refund._meta.fields]


class DisputeSerializer(serializers.ModelSerializer):
    booking_id = serializers.IntegerField(source='payment.booking_id', read_only=True)
    owner_payout_sent = serializers.SerializerMethodField()

    class Meta:
        model = Dispute
        fields = '__all__'
        read_only_fields = [f.name for f in Dispute._meta.fields]

    def get_owner_payout_sent(self, obj) -> bool:
        return bool(obj.payment.payout_reference)
