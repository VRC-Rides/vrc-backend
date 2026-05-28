import hashlib
import hmac
import json
import os

from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from accounts.models import User
from bookings.models import Booking
from .models import Deposit, Payment
from .permissions import CanCreatePayment, IsPaymentAdminOrScoped
from .serializers import (
    DepositSerializer,
    PaymentCreateSerializer,
    PaymentSerializer,
    RefundSerializer,
)
from .connect import apply_stripe_account_update
from .services import (
    complete_webhook_event,
    create_booking_payment,
    fetch_gateway_status,
    mark_payment_failed,
    mark_payment_succeeded,
    register_webhook_event,
    refund_payment,
)


class PaymentViewSet(ModelViewSet):
    queryset = Payment.objects.none()
    serializer_class = PaymentSerializer
    permission_classes = [CanCreatePayment, IsPaymentAdminOrScoped]
    throttle_classes = [ScopedRateThrottle]

    def get_throttles(self):
        # Heavier throttle on create + refund (anything that talks to a gateway).
        if self.action in {'create', 'refund'}:
            self.throttle_scope = 'payments_mutate'
        else:
            self.throttle_scope = 'payments_read'
        return super().get_throttles()

    def get_queryset(self):
        queryset = Payment.objects.select_related(
            'customer',
            'organization',
            'booking',
            'booking__vehicle',
            'booking__vehicle__organization',
        ).all().order_by('-id')

        user = self.request.user
        if user.is_superuser or user.role == User.Role.ADMIN:
            return queryset
        if user.role == User.Role.CUSTOMER:
            return queryset.filter(customer=user)
        if user.role == User.Role.HOST_STAFF:
            return queryset.filter(organization__members__user=user).distinct()
        return Payment.objects.none()

    def create(self, request, *args, **kwargs):
        serializer = PaymentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        booking = get_object_or_404(
            Booking.objects.select_related('vehicle', 'vehicle__organization', 'user', 'vehicle__organization__owner'),
            id=serializer.validated_data['booking_id'],
        )

        if request.user.role == User.Role.CUSTOMER and booking.user_id != request.user.id:
            raise PermissionDenied("Customers can only pay for their own bookings.")

        if booking.vehicle.organization is None:
            raise ValidationError("Booked vehicle does not belong to an organization.")

        # Payment is always attributed to the booking owner (customer). Admins can create
        # payments on behalf of customers; the service expects the charge customer.
        customer = booking.user

        idempotency_key = request.headers.get("Idempotency-Key")
        try:
            payment = create_booking_payment(
                booking=booking,
                customer=customer,
                idempotency_key=idempotency_key,
            )
        except (ValueError, ImproperlyConfigured) as exc:
            raise ValidationError(str(exc)) from exc

        output = PaymentSerializer(payment)
        return Response(output.data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        raise PermissionDenied("Direct payment updates are not allowed.")

    def partial_update(self, request, *args, **kwargs):
        raise PermissionDenied("Direct payment updates are not allowed.")

    def destroy(self, request, *args, **kwargs):
        raise PermissionDenied("Payment deletion is not allowed.")

    @action(detail=True, methods=['get'], url_path='status')
    def payment_status(self, request, pk=None):
        payment = self.get_object()
        gateway_payload = fetch_gateway_status(payment=payment)
        return Response(
            {
                'payment_id': payment.id,
                'status': payment.status,
                'gateway': payment.gateway,
                'gateway_status': gateway_payload.get('status'),
                'gateway_reference': gateway_payload.get('id'),
            }
        )

    @action(detail=True, methods=['post'], url_path='refund')
    def refund(self, request, pk=None):
        payment = self.get_object()
        serializer = RefundSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        if request.user.role == User.Role.CUSTOMER and payment.customer_id != request.user.id:
            raise PermissionDenied("Customers can only refund their own payments.")

        if (
            request.user.role == User.Role.HOST_STAFF
            and (
                payment.organization is None
                or not payment.organization.members.filter(user=request.user).exists()
            )
        ):
            raise PermissionDenied("Host staff can only refund payments for their organization.")

        try:
            payment = refund_payment(payment=payment, amount=serializer.validated_data.get('amount'))
        except (ValueError, ImproperlyConfigured) as exc:
            raise ValidationError(str(exc)) from exc

        return Response(PaymentSerializer(payment).data, status=status.HTTP_200_OK)


class DepositViewSet(ModelViewSet):
    queryset = Deposit.objects.select_related('user', 'payment').all().order_by('-id')
    serializer_class = DepositSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = Deposit.objects.select_related('user', 'payment').all().order_by('-id')
        if user.is_superuser or user.role == User.Role.ADMIN:
            return queryset
        if user.role == User.Role.CUSTOMER:
            return queryset.filter(user=user)
        return queryset.none()


class StripeWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        import stripe

        signature = request.META.get("HTTP_STRIPE_SIGNATURE", "")
        payload = request.body
        secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")

        try:
            event = stripe.Webhook.construct_event(payload=payload, sig_header=signature, secret=secret)
        except Exception as exc:
            raise AuthenticationFailed(f"Invalid Stripe webhook: {exc}") from exc

        event_id = event.get("id", "")
        event_type = event.get("type")
        event_payload = event.to_dict_recursive() if hasattr(event, "to_dict_recursive") else dict(event)
        webhook_event, is_duplicate = register_webhook_event(
            provider="stripe",
            event_id=event_id,
            event_type=event_type or "",
            payload=event_payload,
        )
        if is_duplicate:
            return Response({"detail": "duplicate_ignored"}, status=status.HTTP_200_OK)

        data_obj = event.get("data", {}).get("object", {})

        # Connect account updates: reconcile org payout-eligibility state.
        # These events don't carry a payment_intent id, so we handle them
        # before the payment-intent branch below.
        if event_type == "account.updated":
            apply_stripe_account_update(account=data_obj)
            if webhook_event:
                complete_webhook_event(event=webhook_event, payment=None)
            return Response({"detail": "processed"}, status=status.HTTP_200_OK)

        payment_intent_id = data_obj.get("id")
        if not payment_intent_id:
            # Malformed event from Stripe — 200 would tell them we processed it.
            # 400 signals a bad payload so Stripe surfaces it in their dashboard.
            if webhook_event:
                complete_webhook_event(event=webhook_event, payment=None)
            return Response(
                {"detail": "Malformed event: no payment intent id."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payment = Payment.objects.filter(transaction_id=payment_intent_id).first()
        if not payment:
            # No matching payment is not a webhook delivery error — ack to stop retries.
            if webhook_event:
                complete_webhook_event(event=webhook_event, payment=None)
            return Response({"detail": "Payment not found."}, status=status.HTTP_200_OK)

        if event_type in {"payment_intent.succeeded"}:
            mark_payment_succeeded(payment=payment, transaction_id=payment_intent_id)
        elif event_type in {"payment_intent.payment_failed", "charge.failed"}:
            mark_payment_failed(payment=payment, transaction_id=payment_intent_id)
        # Other events (requires_action for 3DS, processing, canceled, etc.) are
        # acknowledged but do not transition state — explicit handling can be added later.
        if webhook_event:
            complete_webhook_event(event=webhook_event, payment=payment)
        return Response({"detail": "processed"}, status=status.HTTP_200_OK)


class RazorpayWebhookView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        signature = request.META.get("HTTP_X_RAZORPAY_SIGNATURE", "")
        secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
        body_raw = request.body
        expected_signature = hmac.new(
            secret.encode("utf-8"),
            body_raw,
            hashlib.sha256,
        ).hexdigest()
        if not secret or not hmac.compare_digest(signature, expected_signature):
            raise AuthenticationFailed("Invalid Razorpay webhook signature.")

        event_id_header = request.META.get("HTTP_X_RAZORPAY_EVENT_ID")
        if not event_id_header:
            return Response(
                {"detail": "Missing X-Razorpay-Event-Id header."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            body = json.loads(body_raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return Response({"detail": "Invalid JSON payload."}, status=status.HTTP_400_BAD_REQUEST)
        event = body.get("event")
        payload = body.get("payload", {})
        event_id = event_id_header
        webhook_event, is_duplicate = register_webhook_event(
            provider="razorpay",
            event_id=event_id,
            event_type=event or "",
            payload=body,
        )
        if is_duplicate:
            return Response({"detail": "duplicate_ignored"}, status=status.HTTP_200_OK)

        entity = payload.get("payment", {}).get("entity", {})
        payment_id = entity.get("id")

        if not payment_id:
            if webhook_event:
                complete_webhook_event(event=webhook_event, payment=None)
            return Response(
                {"detail": "Malformed event: no payment id."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payment = Payment.objects.filter(transaction_id=payment_id).first()
        if not payment:
            if webhook_event:
                complete_webhook_event(event=webhook_event, payment=None)
            return Response({"detail": "Payment not found."}, status=status.HTTP_200_OK)

        if event in {"payment.captured"}:
            mark_payment_succeeded(payment=payment, transaction_id=payment_id)
        elif event in {"payment.failed"}:
            mark_payment_failed(payment=payment, transaction_id=payment_id)
        if webhook_event:
            complete_webhook_event(event=webhook_event, payment=payment)
        return Response({"detail": "processed"}, status=status.HTTP_200_OK)
