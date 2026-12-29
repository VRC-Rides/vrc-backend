import hashlib
import hmac
import json
import logging
import os

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from bookings.models import Booking
from vrcrides.access import is_admin, org_ids_for
from vrcrides.permissions import IsAdminOnly

from .models import Deposit, Dispute, Payment, Refund
from .serializers import (
    DepositSerializer,
    DisputeSerializer,
    PaymentCreateSerializer,
    PaymentSerializer,
    RefundRecordSerializer,
    RefundSerializer,
)
from .services import (
    PaymentError,
    capture_deposit,
    complete_webhook_event,
    create_booking_payment,
    fetch_gateway_status,
    mark_payment_failed,
    mark_payment_succeeded,
    process_stripe_account_event,
    process_stripe_event,
    record_webhook_failure,
    refund_payment,
    register_webhook_event,
    sync_payment_with_gateway,
)

logger = logging.getLogger(__name__)


def _scoped_payments(user):
    queryset = Payment.objects.select_related(
        'customer', 'organization', 'booking', 'booking__vehicle', 'booking__vehicle__organization'
    ).order_by('-id')
    if is_admin(user):
        return queryset
    from django.db.models import Q

    return queryset.filter(Q(customer=user) | Q(organization_id__in=org_ids_for(user))).distinct()


class PaymentViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin, GenericViewSet):
    """Renters pay for their own bookings; owners see payments for their cars;
    admins see everything. Payments are never edited or deleted via the API."""

    queryset = Payment.objects.none()
    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]

    def get_throttles(self):
        self.throttle_scope = 'payments_mutate' if self.action in {'create', 'refund'} else 'payments_read'
        return super().get_throttles()

    def get_queryset(self):
        queryset = _scoped_payments(self.request.user)
        booking_id = self.request.query_params.get('booking')
        if booking_id and booking_id.isdigit():
            queryset = queryset.filter(booking_id=int(booking_id))
        return queryset

    def list(self, request, *args, **kwargs):
        """Owners may filter by payout state (?payout=upcoming|on_hold|paid|none); totals ride along."""
        from .payout_view import payout_totals, payout_totals_by_currency, payout_view

        wanted = request.query_params.get('payout')
        if not wanted and request.query_params.get('totals') != '1':
            return super().list(request, *args, **kwargs)
        from vrcrides.access import org_ids_for

        owned = list(self.get_queryset().filter(organization_id__in=org_ids_for(request.user))
                     .select_related('organization__owner', 'booking__vehicle'))
        rows = [p for p in owned if not wanted or payout_view(p)['state'] == wanted]
        page = self.paginate_queryset(rows)
        data = self.get_serializer(page if page is not None else rows, many=True).data
        response = self.get_paginated_response(data) if page is not None else Response({'results': data})
        response.data['totals'] = payout_totals(owned)
        response.data['totals_by_currency'] = payout_totals_by_currency(owned)
        return response

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'viewer': self.request.user}

    def create(self, request, *args, **kwargs):
        serializer = PaymentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        booking = get_object_or_404(
            Booking.objects.select_related('vehicle', 'vehicle__organization', 'user'),
            id=serializer.validated_data['booking_id'],
        )
        if booking.user_id != request.user.id:
            raise PermissionDenied('You can only pay for your own bookings.')
        try:
            payment = create_booking_payment(
                booking=booking,
                customer=request.user,
                idempotency_key=request.headers.get('Idempotency-Key'),
            )
        except (ValueError, ImproperlyConfigured) as exc:
            raise ValidationError(str(exc)) from exc
        return Response(PaymentSerializer(payment, context=self.get_serializer_context()).data,
                        status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='test_pay')
    def test_pay(self, request, pk=None):
        """QA only: "Test payment, no real money". {"outcome": "success" | "decline"}. 404 on the live site."""
        from .models import TestPaymentIntent
        from .services import mark_payment_authorized, test_payments_active

        if not test_payments_active():
            raise Http404
        payment = self.get_object()
        if payment.customer_id != request.user.id:
            raise PermissionDenied('You can only pay for your own bookings.')
        intent = TestPaymentIntent.objects.filter(pk=payment.transaction_id).first()
        if intent is None:
            raise ValidationError('This is not a test payment.')
        outcome = request.data.get('outcome')
        if outcome not in ('success', 'decline'):
            raise ValidationError({'outcome': 'Choose success or decline.'})
        if payment.status in (Payment.Status.PENDING, Payment.Status.FAILED):
            if outcome == 'decline':
                payment = mark_payment_failed(payment=payment)
            else:
                with transaction.atomic():
                    TestPaymentIntent.objects.filter(pk=intent.pk, status='requires_payment_method').update(
                        status='requires_capture' if intent.capture_method == 'manual' else 'succeeded')
                intent.refresh_from_db()
                if intent.status == 'requires_capture':
                    payment = mark_payment_authorized(payment=payment)
                elif intent.status == 'succeeded':
                    payment = mark_payment_succeeded(payment=payment)
        payment.refresh_from_db()
        return Response(PaymentSerializer(payment, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['get'], url_path='status')
    def payment_status(self, request, pk=None):
        payment = sync_payment_with_gateway(self.get_object())
        gateway_payload = fetch_gateway_status(payment=payment)
        return Response({
            'payment_id': payment.id,
            'status': payment.status,
            'booking_status': Booking.objects.filter(pk=payment.booking_id).values_list('status', flat=True).first(),
            'gateway': payment.gateway,
            'gateway_status': gateway_payload.get('status'),
            'gateway_reference': gateway_payload.get('id'),
        })

    @action(detail=True, methods=['post'], url_path='refund')
    def refund(self, request, pk=None):
        """Direct refund: admin only. Renters and owners cancel through the booking
        cancellation flow, which applies the cancellation policy."""
        if not is_admin(request.user):
            raise PermissionDenied('Refunds are issued through booking cancellation.')
        payment = self.get_object()
        serializer = RefundSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            payment = refund_payment(
                payment=payment,
                amount=serializer.validated_data.get('amount'),
                actor=request.user,
                note=serializer.validated_data.get('note', ''),
                idempotency_key=request.headers.get('Idempotency-Key') or None,
            )
        except (ValueError, ImproperlyConfigured) as exc:
            raise ValidationError(str(exc)) from exc
        return Response(PaymentSerializer(payment, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'], url_path='hold')
    def hold(self, request, pk=None):
        if not is_admin(request.user):
            raise PermissionDenied()
        payment = self.get_object()
        hold = bool(request.data.get('hold', True))
        Payment.objects.filter(pk=payment.pk).update(
            payout_hold=hold, payout_hold_reason=(request.data.get('reason') or 'Admin hold')[:200] if hold else ''
        )
        payment.refresh_from_db()
        return Response(PaymentSerializer(payment, context=self.get_serializer_context()).data)


class DepositViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    serializer_class = DepositSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from django.db.models import Q

        user = self.request.user
        queryset = Deposit.objects.select_related('user', 'payment', 'booking').order_by('-id')
        if is_admin(user):
            return queryset
        return queryset.filter(Q(user=user) | Q(booking__vehicle__organization_id__in=org_ids_for(user))).distinct()

    @action(detail=True, methods=['post'])
    def capture(self, request, pk=None):
        if not is_admin(request.user):
            raise PermissionDenied('Only an admin can approve a deposit capture.')
        deposit = self.get_object()
        try:
            deposit = capture_deposit(deposit, amount=request.data.get('amount'), approved_by=request.user)
        except (ValueError, TypeError, ImproperlyConfigured) as exc:
            raise ValidationError(str(exc)) from exc
        return Response(DepositSerializer(deposit).data)


def _verify_stripe_event(payload: bytes, signature: str):
    import stripe

    secrets = [s for s in (os.getenv('STRIPE_WEBHOOK_SECRET', ''), os.getenv('STRIPE_CONNECT_WEBHOOK_SECRET', '')) if s]
    last_exc = None
    for secret in secrets:
        try:
            return stripe.Webhook.construct_event(payload=payload, sig_header=signature, secret=secret)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    raise AuthenticationFailed(f'Invalid Stripe webhook: {last_exc}')


class StripeWebhookView(APIView):
    """Platform and Connect events (separate endpoints in Stripe can share this URL;
    each endpoint's signing secret is accepted)."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        event = _verify_stripe_event(request.body, request.META.get('HTTP_STRIPE_SIGNATURE', ''))
        from .gateways.stripe import _plain

        event_payload = _plain(event)
        event_id = event_payload.get('id', '')
        event_type = event_payload.get('type') or ''
        try:
            with transaction.atomic():
                webhook_event, already = register_webhook_event(
                    provider='stripe', event_id=event_id, event_type=event_type, payload=event_payload
                )
                if already:
                    return Response({'detail': 'duplicate_ignored'}, status=status.HTTP_200_OK)
                outcome, payment = process_stripe_event(event_payload)
                complete_webhook_event(event=webhook_event, payment=payment)
        except Exception as exc:  # noqa: BLE001 - not marked processed: Stripe retries
            logger.exception('Stripe webhook %s (%s) failed', event_id, event_type)
            record_webhook_failure(provider='stripe', event_id=event_id, event_type=event_type, error=str(exc))
            return Response({'detail': 'processing_failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if outcome == 'malformed':
            return Response({'detail': 'Malformed event: no payment intent id.'}, status=status.HTTP_400_BAD_REQUEST)
        if outcome == 'not_found':
            return Response({'detail': 'Payment not found.'}, status=status.HTTP_200_OK)
        return Response({'detail': 'processed'}, status=status.HTTP_200_OK)


class StripeAccountEventsWebhookView(APIView):
    """Accounts v2 events (thin events) from their own event destination, signed with
    STRIPE_ACCOUNTS_WEBHOOK_SECRET. The payload is only a pointer: the owner's account is
    re-read from Stripe. Non-2xx makes Stripe redeliver."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        import stripe

        secret = os.getenv('STRIPE_ACCOUNTS_WEBHOOK_SECRET', '')
        payload = request.body.decode('utf-8')
        try:
            if not secret:
                raise ValueError('STRIPE_ACCOUNTS_WEBHOOK_SECRET is not set')
            stripe.WebhookSignature.verify_header(payload, request.META.get('HTTP_STRIPE_SIGNATURE', ''), secret,
                                                  stripe.Webhook.DEFAULT_TOLERANCE)
            event = json.loads(payload)
        except Exception as exc:  # noqa: BLE001
            raise AuthenticationFailed(f'Invalid Stripe account event: {type(exc).__name__}') from exc
        event_id, event_type = event.get('id') or '', event.get('type') or ''
        try:
            with transaction.atomic():
                webhook_event, already = register_webhook_event(
                    provider='stripe', event_id=event_id, event_type=event_type, payload=event)
                if already:
                    return Response({'detail': 'duplicate_ignored'}, status=status.HTTP_200_OK)
                process_stripe_account_event(event)
                complete_webhook_event(event=webhook_event, payment=None)
        except Exception as exc:  # noqa: BLE001 - not marked processed: Stripe retries
            logger.exception('Stripe account event %s (%s) failed', event_id, event_type)
            record_webhook_failure(provider='stripe', event_id=event_id, event_type=event_type, error=str(exc))
            return Response({'detail': 'processing_failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'detail': 'processed'}, status=status.HTTP_200_OK)


class RazorpayWebhookView(APIView):
    """Kept for legacy rows only; disabled unless RAZORPAY_ENABLED=true."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        if not settings.RAZORPAY_ENABLED:
            raise Http404()
        signature = request.META.get('HTTP_X_RAZORPAY_SIGNATURE', '')
        secret = os.getenv('RAZORPAY_WEBHOOK_SECRET', '')
        body_raw = request.body
        expected_signature = hmac.new(secret.encode('utf-8'), body_raw, hashlib.sha256).hexdigest()
        if not secret or not hmac.compare_digest(signature, expected_signature):
            raise AuthenticationFailed('Invalid Razorpay webhook signature.')
        event_id = request.META.get('HTTP_X_RAZORPAY_EVENT_ID')
        if not event_id:
            return Response({'detail': 'Missing X-Razorpay-Event-Id header.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            body = json.loads(body_raw.decode('utf-8') or '{}')
        except json.JSONDecodeError:
            return Response({'detail': 'Invalid JSON payload.'}, status=status.HTTP_400_BAD_REQUEST)
        event = body.get('event') or ''
        entity = (body.get('payload') or {}).get('payment', {}).get('entity', {})
        payment_id = entity.get('id')
        with transaction.atomic():
            webhook_event, already = register_webhook_event(
                provider='razorpay', event_id=event_id, event_type=event, payload=body
            )
            if already:
                return Response({'detail': 'duplicate_ignored'}, status=status.HTTP_200_OK)
            if not payment_id:
                complete_webhook_event(event=webhook_event, payment=None)
                return Response({'detail': 'Malformed event: no payment id.'}, status=status.HTTP_400_BAD_REQUEST)
            payment = Payment.objects.filter(transaction_id=payment_id).first()
            if payment and event == 'payment.captured':
                mark_payment_succeeded(payment=payment, transaction_id=payment_id)
            elif payment and event == 'payment.failed':
                mark_payment_failed(payment=payment, transaction_id=payment_id)
            complete_webhook_event(event=webhook_event, payment=payment)
        return Response({'detail': 'processed'}, status=status.HTTP_200_OK)


class AdminRefundViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Admin: every refund with its transfer reversal."""

    permission_classes = [IsAdminOnly]
    serializer_class = RefundRecordSerializer
    queryset = Refund.objects.select_related('payment').order_by('-id')

    def get_queryset(self):
        queryset = super().get_queryset()
        wanted = self.request.query_params.get('status')
        if wanted:
            queryset = queryset.filter(status=wanted)
        return queryset

    @action(detail=False, methods=['get'])
    def unresolved_count(self, request):
        """Failed refunds an admin must resolve (each one blocks that owner's payout)."""
        return Response({'count': Refund.objects.filter(status=Refund.Status.FAILED).count()})

    def _resolve(self, request, fn, **kwargs):
        from .services import PaymentError

        note = str(request.data.get('note') or '').strip()
        if not note:
            raise ValidationError({'note': ['A note is required: say why you are resolving this refund.']})
        try:
            refund = fn(self.get_object().pk, actor=request.user, note=note, **kwargs)
        except PaymentError as exc:
            raise ValidationError({'detail': str(exc)}) from exc
        return Response(self.get_serializer(refund).data)

    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        """Failed refund: retry now (looks for an existing Stripe refund first). Audited."""
        from .services import resolve_refund_by_retry

        return self._resolve(request, resolve_refund_by_retry)

    @action(detail=True, methods=['post'])
    def link(self, request, pk=None):
        """Failed refund that Stripe did make: record that Stripe refund (re_...). Audited."""
        from .services import link_stripe_refund

        return self._resolve(request, link_stripe_refund,
                             stripe_refund_id=str(request.data.get('stripe_refund_id') or ''))


class AdminDisputeViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, GenericViewSet):
    """Admin: card disputes (the payout is paused while one is open)."""

    permission_classes = [IsAdminOnly]
    serializer_class = DisputeSerializer

    def get_queryset(self):
        queryset = Dispute.objects.select_related('payment').order_by('-id')
        status_filter = self.request.query_params.get('status')
        return queryset.filter(status=status_filter) if status_filter else queryset

    @action(detail=True, methods=['post'], url_path='reverse-owner-transfer')
    def reverse_owner_transfer(self, request, pk=None):
        """Lost dispute: take the money back from the owner's transfer (audited)."""
        from .services import reverse_owner_transfer_for_dispute

        try:
            dispute = reverse_owner_transfer_for_dispute(self.get_object(), actor=request.user,
                                                         note=str(request.data.get('note') or ''))
        except PaymentError as exc:
            raise ValidationError({'detail': str(exc)}) from exc
        return Response(self.get_serializer(dispute).data)
