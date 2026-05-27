from rest_framework import serializers

from .models import Deposit, Payment


class PaymentSerializer(serializers.ModelSerializer):
    # Transient, non-persistent gateway data needed by the frontend to complete
    # the charge (Stripe client_secret, Razorpay order_id+key_id). Only populated
    # immediately after create_booking_payment(); always null on list/retrieve.
    provider_data = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = '__all__'
        read_only_fields = [
            'id',
            'customer',
            'organization',
            'amount',
            'currency',
            'status',
            'gateway',
            'transaction_id',
            'idempotency_key',
            'commission_amount',
            'host_payout_amount',
            'refunded_amount',
            'payout_status',
            'payout_reference',
            'payout_attempts',
            'payout_last_error',
            'created_at',
            'updated_at',
            'provider_data',
        ]

    def get_provider_data(self, obj):
        return getattr(obj, '_provider_data', None)


class PaymentCreateSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()


class RefundSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)


class DepositSerializer(serializers.ModelSerializer):
    class Meta:
        model = Deposit
        fields = '__all__'
        read_only_fields = ['id', 'created_at']
