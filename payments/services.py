import os
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.utils import timezone

from bookings.models import Booking

from .gateways.razorpay import RazorpayGateway
from .gateways.stripe import StripeGateway
from .models import OrganizationPaymentSettings, Payment, PaymentWebhookEvent

SUCCESS_STATUSES = {"succeeded", "paid", "captured"}


def _resolve_gateway(customer_country: str, host_country: str) -> str:
    """
    Multi-country routing:
    - Any India leg (customer or host) uses Razorpay.
    - US-only routes use Stripe.
    """
    if customer_country == "IN" or host_country == "IN":
        return Payment.Gateway.RAZORPAY
    return Payment.Gateway.STRIPE


def _resolve_currency(payment_settings: OrganizationPaymentSettings, customer_country: str) -> str:
    if payment_settings.preferred_currency:
        return payment_settings.preferred_currency.upper()
    return "INR" if customer_country == "IN" else "USD"


def _commission_amount(amount: Decimal) -> Decimal:
    percent = Decimal(os.getenv("PLATFORM_COMMISSION_PERCENT", "15"))
    return (amount * percent / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _get_gateway_adapter(gateway: str):
    if gateway == Payment.Gateway.STRIPE:
        if not os.getenv("STRIPE_SECRET_KEY"):
            raise ImproperlyConfigured("STRIPE_SECRET_KEY is not configured.")
        return StripeGateway()
    if gateway == Payment.Gateway.RAZORPAY:
        if not (os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET")):
            raise ImproperlyConfigured("RAZORPAY_KEY_ID/RAZORPAY_KEY_SECRET are not configured.")
        return RazorpayGateway()
    raise ImproperlyConfigured(f"Unsupported gateway: {gateway}")


def _queue_host_payout(payment: Payment) -> None:
    from .tasks import process_host_payout

    process_host_payout.delay(str(payment.id))


def _notify_payment_succeeded(payment: Payment) -> None:
    from notifications.services import notify

    notify(
        user=payment.customer,
        event="payment_succeeded",
        context={
            "booking_id": payment.booking_id,
            "amount": str(payment.amount),
            "currency": payment.currency,
        },
    )


def _notify_payment_failed(payment: Payment) -> None:
    from notifications.services import notify

    notify(
        user=payment.customer,
        event="payment_failed",
        context={"booking_id": payment.booking_id},
    )


def _notify_refund_issued(payment: Payment, amount) -> None:
    from notifications.services import notify

    notify(
        user=payment.customer,
        event="refund_issued",
        context={
            "booking_id": payment.booking_id,
            "amount": str(amount),
            "currency": payment.currency,
        },
    )


def _is_provider_configured(gateway: str) -> bool:
    if gateway == Payment.Gateway.STRIPE:
        return bool(os.getenv("STRIPE_SECRET_KEY"))
    if gateway == Payment.Gateway.RAZORPAY:
        return bool(os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET"))
    return False


@transaction.atomic
def create_booking_payment(*, booking: Booking, customer, idempotency_key: str | None = None) -> Payment:
    if idempotency_key:
        existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
        if existing:
            if existing.booking_id != booking.id:
                raise ValueError("Idempotency key is already used for a different booking.")
            if existing.customer_id != customer.id:
                raise ValueError("Idempotency key is already used for a different customer.")
            return existing

    # Lock the booking row so concurrent requests cannot create duplicate payments.
    booking = Booking.objects.select_for_update().get(pk=booking.pk)

    # Reject if there is already a payment in progress (PENDING) or completed (SUCCEEDED).
    # This prevents two concurrent requests from each creating a PENDING payment and
    # both calling charge_customer(), which could result in double charges.
    if Payment.objects.filter(
        booking=booking,
        status__in=(Payment.Status.PENDING, Payment.Status.SUCCEEDED),
    ).exists():
        raise ValueError("Cannot charge: booking already has a payment in progress or completed.")

    organization = booking.vehicle.organization
    if organization is None:
        raise ValueError("Booked vehicle is not attached to any organization.")

    if booking.user_id != customer.id:
        raise ValueError("Invalid customer for booking.")

    settings_obj, _ = OrganizationPaymentSettings.objects.get_or_create(organization=organization)
    gateway = _resolve_gateway(customer.country, organization.owner.country)
    if gateway == Payment.Gateway.STRIPE:
        if not settings_obj.stripe_account_id:
            raise ValueError("Host has not started Stripe Connect onboarding.")
        if not settings_obj.stripe_charges_enabled:
            raise ValueError(
                "Host's Stripe Connect account is not yet enabled for charges. "
                "Onboarding must be completed before bookings can be paid."
            )
    if gateway == Payment.Gateway.RAZORPAY and not settings_obj.razorpay_account_id:
        raise ValueError("Host has not registered a Razorpay payout account.")
    currency = _resolve_currency(settings_obj, customer.country)
    amount = booking.total_amount
    commission_amount = _commission_amount(amount)
    host_payout_amount = (amount - commission_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    try:
        with transaction.atomic():
            payment = Payment.objects.create(
                customer=customer,
                organization=organization,
                booking=booking,
                amount=amount,
                currency=currency,
                status=Payment.Status.PENDING,
                gateway=gateway,
                transaction_id=f"pending-{uuid4()}",
                idempotency_key=idempotency_key,
                commission_amount=commission_amount,
                host_payout_amount=host_payout_amount,
            )
    except IntegrityError:
        # Race: another request created a payment with this idempotency_key.
        # Savepoint rolled back; fetch existing and return if booking/customer match.
        if not idempotency_key:
            raise
        existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
        if not existing:
            raise
        if existing.booking_id != booking.id:
            raise ValueError("Idempotency key is already used for a different booking.")
        if existing.customer_id != customer.id:
            raise ValueError("Idempotency key is already used for a different customer.")
        return existing

    # Production flow: create payment intent/order now, then finalize on webhook.
    if not _is_provider_configured(gateway):
        raise ImproperlyConfigured(f"{gateway} gateway credentials are not configured.")

    adapter = _get_gateway_adapter(gateway)
    charge = adapter.charge_customer(
        amount=amount,
        currency=currency,
        metadata={
            "booking_id": str(booking.id),
            "customer_id": str(customer.id),
            "organization_id": str(organization.id),
        },
    )
    payment.transaction_id = charge["id"]

    # Stash gateway data that the frontend needs to complete payment (client_secret
    # for Stripe; order_id+key_id for Razorpay). Not persisted: client_secret is a
    # short-lived token that the client uses once with the gateway directly.
    provider_data = {
        "gateway": gateway,
        "transaction_id": charge["id"],
    }
    for key in ("client_secret", "publishable_key", "order_id", "key_id", "amount", "currency"):
        if key in charge:
            provider_data[key] = charge[key]
    payment._provider_data = provider_data  # noqa: SLF001  (transient response field)

    if charge.get("status", "").lower() not in SUCCESS_STATUSES:
        payment.save(update_fields=["transaction_id", "updated_at"])
        return payment

    payment.status = Payment.Status.SUCCEEDED
    payment.save(update_fields=["transaction_id", "status", "updated_at"])

    booking.status = Booking.Status.CONFIRMED
    booking.save(update_fields=["status"])
    _queue_host_payout(payment)
    return payment


@transaction.atomic
def refund_payment(*, payment: Payment, amount: Decimal | None = None) -> Payment:
    if not payment.gateway:
        raise ValueError("Payment gateway is not set for this payment.")

    # Re-fetch under row lock so two concurrent refund requests can't both pass the
    # remaining-balance check and double-refund the customer.
    payment = Payment.objects.select_for_update().get(pk=payment.pk)

    if payment.status not in {Payment.Status.SUCCEEDED, Payment.Status.REFUNDED}:
        raise ValueError("Only succeeded/refunded payments can be refunded.")

    remaining = (payment.amount - payment.refunded_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if remaining <= 0:
        raise ValueError("Cannot refund beyond booking amount.")

    refund_amount = remaining if amount is None else amount
    if refund_amount <= 0 or refund_amount > remaining:
        raise ValueError("Cannot refund beyond booking amount.")

    adapter = _get_gateway_adapter(payment.gateway)
    adapter.refund_payment(payment.transaction_id, refund_amount)

    payment.refunded_amount = (payment.refunded_amount + refund_amount).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    payment.status = Payment.Status.REFUNDED if payment.refunded_amount == payment.amount else Payment.Status.SUCCEEDED
    payment.save(update_fields=["refunded_amount", "status", "updated_at"])
    _notify_refund_issued(payment, refund_amount)
    return payment


def fetch_gateway_status(*, payment: Payment) -> dict:
    if not payment.gateway:
        raise ValueError("Payment gateway is not set for this payment.")

    adapter = _get_gateway_adapter(payment.gateway)
    return adapter.fetch_status(payment.transaction_id)


@transaction.atomic
def mark_payment_succeeded(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    if transaction_id:
        payment.transaction_id = transaction_id

    if payment.status == Payment.Status.SUCCEEDED:
        # Ensure any provided transaction_id is persisted even on idempotent replays.
        if transaction_id:
            payment.updated_at = timezone.now()
            payment.save(update_fields=["transaction_id", "updated_at"])
        return payment

    payment.status = Payment.Status.SUCCEEDED
    payment.updated_at = timezone.now()
    payment.save(update_fields=["transaction_id", "status", "updated_at"])

    booking = payment.booking
    booking.status = Booking.Status.CONFIRMED
    booking.save(update_fields=["status"])

    _queue_host_payout(payment)
    _notify_payment_succeeded(payment)
    return payment


@transaction.atomic
def mark_payment_failed(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    if transaction_id:
        payment.transaction_id = transaction_id
    payment.status = Payment.Status.FAILED
    payment.updated_at = timezone.now()
    payment.save(update_fields=["transaction_id", "status", "updated_at"])
    _notify_payment_failed(payment)
    return payment


def register_webhook_event(*, provider: str, event_id: str, event_type: str, payload: dict) -> tuple[PaymentWebhookEvent | None, bool]:
    """
    Creates webhook event record; returns (event, is_duplicate).
    Duplicate replay events are ignored safely.
    """
    try:
        with transaction.atomic():
            event = PaymentWebhookEvent.objects.create(
                provider=provider,
                event_id=event_id,
                event_type=event_type,
                payload=payload,
                processed=False,
            )
            return event, False
    except IntegrityError:
        return None, True


def complete_webhook_event(*, event: PaymentWebhookEvent, payment: Payment | None = None) -> None:
    event.payment = payment
    event.processed = True
    event.processed_at = timezone.now()
    event.save(update_fields=["payment", "processed", "processed_at"])

