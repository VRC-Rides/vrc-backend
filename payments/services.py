"""
Payments: rental charge, refunds, payouts, disputes, webhooks.

Rules that matter (each has a regression test in payments/tests_money.py):
* Only a booking in `awaiting_payment` (inside its payment window) can be paid.
* Re-opening checkout returns the existing usable PaymentIntent (no 400, no duplicate),
  also after a declined card; a booking never has two payable intents.
* A payment that lands after the booking stopped being payable is refunded in full
  automatically and never re-confirms the booking.
* Only a successful payment confirms a booking.
* Owner payout = owner share of what was kept (deposit is never included), sent
  24h after completion as a Transfer linked to the charge, in the charge's
  settlement currency, with a stable idempotency key.
* The settlement currency is never guessed: until Stripe reports it (charge.updated,
  or a re-fetch before payout) the payout is held and admins are alerted.
* A refund after payout reverses the transfer proportionally.
* Direct refunds are admin-only; everything else goes through the cancellation policy.
"""

import logging
import os
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from bookings.models import Booking

from .gateways.stripe import USABLE_INTENT_STATUSES, StripeGateway, to_minor
from .models import Deposit, Dispute, OrganizationPaymentSettings, Payment, PaymentWebhookEvent, Refund

logger = logging.getLogger(__name__)

CENTS = Decimal('0.01')
SUCCESS_STATUSES = {'succeeded', 'paid', 'captured'}
PAID_STATUSES = (Payment.Status.SUCCEEDED, Payment.Status.REFUNDED)
# FAILED stays "open": after a decline Stripe keeps the intent payable with another card.
OPEN_STATUSES = (Payment.Status.PENDING, Payment.Status.FAILED)
# Card hold: authorized at the bank, charged (captured) only when the booking is approved.
HOLD_STATUSES = (Payment.Status.AUTHORIZED,)
AUTHORIZED_INTENT_STATUSES = {'requires_capture'}


def _q(value) -> Decimal:
    return Decimal(value).quantize(CENTS, rounding=ROUND_HALF_UP)


class PaymentError(ValueError):
    """Business-rule violation, safe to show to the user."""


def _get_gateway_adapter(gateway: str = Payment.Gateway.STRIPE):
    if gateway == Payment.Gateway.STRIPE:
        if not os.getenv('STRIPE_SECRET_KEY'):
            if test_payments_active():
                from .gateways.test_payments import TestPaymentsGateway

                return TestPaymentsGateway()
            raise ImproperlyConfigured('STRIPE_SECRET_KEY is not configured.')
        return StripeGateway()
    if gateway == Payment.Gateway.RAZORPAY and settings.RAZORPAY_ENABLED:
        from .gateways.razorpay import RazorpayGateway

        return RazorpayGateway()
    raise ImproperlyConfigured(f'Unsupported gateway: {gateway}')


def test_payments_active() -> bool:
    """QA only, while the QA site has no Stripe test keys: a "Test payment, no real money" step.
    QA_TOOLS is refused at start-up outside staging/development (vrcrides/environment.py); checked again here."""
    return bool(getattr(settings, 'QA_TOOLS', False)) and settings.ENVIRONMENT in ('staging', 'development') \
        and not os.getenv('STRIPE_SECRET_KEY')


# ---------------------------------------------------------------------------
# Notifications / alerts
# ---------------------------------------------------------------------------
def _notify(user, event, **context):
    from notifications.services import notify

    notify(user=user, event=event, context=context)


def alert_admins(subject: str, body: str, **metadata) -> None:
    from notifications.services import alert_admins as _alert

    _alert(subject=subject, body=body, metadata=metadata)


# ---------------------------------------------------------------------------
# Charge
# ---------------------------------------------------------------------------
def _provider_data(payment: Payment, intent: dict) -> dict:
    data = {'gateway': payment.gateway, 'transaction_id': payment.transaction_id}
    for key in ('client_secret', 'publishable_key', 'status', 'test_mode'):
        if intent.get(key):
            data[key] = intent[key]
    data['amount'] = str(payment.amount)
    data['currency'] = payment.currency
    return data


def _check_payable(booking: Booking, customer) -> None:
    if booking.user_id != customer.id:
        raise PaymentError('Invalid customer for booking.')
    if booking.status not in Booking.PAYABLE_STATUSES:
        raise PaymentError('This booking can no longer be paid.')
    if booking.expires_at and booking.expires_at <= timezone.now():
        raise PaymentError('The payment window for this booking has closed.')
    organization = booking.vehicle.organization
    if organization is None:
        raise PaymentError('Booked vehicle is not attached to any organization.')
    settings_obj = OrganizationPaymentSettings.objects.filter(organization=organization).first()
    if not settings_obj or not settings_obj.payouts_ready:
        raise PaymentError("The owner's payout account is not ready, so this car can't be paid for yet.")
    from bookings.eligibility import payment_blockers

    blockers = payment_blockers(booking)
    if blockers:
        raise PaymentError(' '.join(blockers))


def create_booking_payment(*, booking: Booking, customer, idempotency_key: str | None = None) -> Payment:
    """Create (or resume) the renter's PaymentIntent for a booking."""
    with transaction.atomic():
        booking = Booking.objects.select_for_update(of=('self',)).select_related('vehicle__organization').get(pk=booking.pk)

        if idempotency_key:
            existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
            if existing:
                if existing.booking_id != booking.id:
                    raise PaymentError('Idempotency key is already used for a different booking.')
                if existing.customer_id != customer.id:
                    raise PaymentError('Idempotency key is already used for a different customer.')
                if existing.status in PAID_STATUSES or existing.status in HOLD_STATUSES:
                    return _resume(existing)
                # Not paid (e.g. the card was declined): same checks and resume rules as a
                # first attempt below, so the renter always gets a usable client_secret.

        if Payment.objects.filter(booking=booking, status__in=PAID_STATUSES).exists():
            raise PaymentError('This booking is already paid.')
        held = Payment.objects.filter(booking=booking, status__in=HOLD_STATUSES).first()
        if held is not None:
            return _resume(held)  # a double click after the card was held

        _check_payable(booking, customer)

        # At most one payable intent per booking: resume the newest open one (a declined
        # card leaves the intent open at Stripe) and cancel any other.
        keep = None
        for open_payment in Payment.objects.filter(booking=booking, status__in=OPEN_STATUSES).order_by('-id'):
            resumed = _resume(open_payment)
            if resumed.status in PAID_STATUSES or resumed.status in HOLD_STATUSES:
                return resumed
            if resumed.status != Payment.Status.PENDING:
                continue  # cancelled at the gateway
            if keep is None:
                keep = resumed
            elif _cancel_intent(resumed):
                return mark_payment_succeeded(payment=resumed)
        if keep is not None:
            return keep

        if idempotency_key:
            # The key's earlier payment is closed (its intent was cancelled): move the key
            # to the new attempt so the client can keep sending the same one.
            Payment.objects.filter(idempotency_key=idempotency_key).update(idempotency_key=None)

        payment = Payment.objects.create(
            customer=customer,
            organization=booking.vehicle.organization,
            booking=booking,
            amount=booking.total_amount,
            currency=booking.currency,
            status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE,
            transaction_id=f'pending-{uuid4()}',
            idempotency_key=idempotency_key,
            # Commission and payout come from the booking snapshot; deposit never included.
            commission_amount=booking.commission_amount,
            host_payout_amount=booking.owner_payout_amount,
        )
        adapter = _get_gateway_adapter(payment.gateway)
        customer_id = None
        if hasattr(adapter, 'ensure_customer'):
            try:
                customer_id = adapter.ensure_customer(user=customer)
                if customer_id and customer.stripe_customer_id != customer_id:
                    customer.stripe_customer_id = customer_id
                    customer.save(update_fields=['stripe_customer_id'])
            except Exception:  # noqa: BLE001 - a missing customer only disables the saved-card deposit
                logger.exception('Could not create Stripe customer for user %s', customer.id)
                customer_id = None
        charge = adapter.charge_customer(
            amount=payment.amount,
            currency=payment.currency,
            metadata={
                'kind': 'rental',
                'booking_id': str(booking.id),
                'payment_id': str(payment.id),
                'customer_id': str(customer.id),
                'organization_id': str(payment.organization_id),
            },
            idempotency_key=f'booking-{booking.id}-payment-{payment.id}',
            customer_id=customer_id,
            capture_method='manual',
        )
        payment.transaction_id = charge['id']
        payment.save(update_fields=['transaction_id', 'updated_at'])
        payment._provider_data = _provider_data(payment, charge)  # noqa: SLF001

    status = (charge.get('status') or '').lower()
    if status in AUTHORIZED_INTENT_STATUSES:
        payment = mark_payment_authorized(payment=payment, transaction_id=charge['id'])
        payment._provider_data = _provider_data(payment, charge)  # noqa: SLF001
    elif status in SUCCESS_STATUSES:
        payment = mark_payment_succeeded(payment=payment, transaction_id=charge['id'])
        payment._provider_data = _provider_data(payment, charge)  # noqa: SLF001
    return payment


def _resume(payment: Payment) -> Payment:
    """Return a payment with a usable client_secret, syncing with the gateway.

    A FAILED payment whose intent is still open at Stripe (a declined card leaves it
    in requires_payment_method) is reopened as PENDING: the renter retries on the
    same intent instead of a second one being created."""
    if payment.status not in OPEN_STATUSES or payment.transaction_id.startswith('pending-'):
        payment._provider_data = {'gateway': payment.gateway, 'transaction_id': payment.transaction_id,  # noqa: SLF001
                                  'status': payment.status, 'amount': str(payment.amount), 'currency': payment.currency}
        return payment
    adapter = _get_gateway_adapter(payment.gateway)
    intent = adapter.retrieve_intent(payment.transaction_id)
    status = (intent.get('status') or '').lower()
    if status in USABLE_INTENT_STATUSES:
        if payment.status == Payment.Status.FAILED:
            Payment.objects.filter(pk=payment.pk, status=Payment.Status.FAILED).update(
                status=Payment.Status.PENDING, updated_at=timezone.now()
            )
            payment.refresh_from_db()
        payment._provider_data = _provider_data(payment, intent)  # noqa: SLF001
        return payment
    if status in AUTHORIZED_INTENT_STATUSES:
        payment = mark_payment_authorized(payment=payment, transaction_id=payment.transaction_id)
    elif status in SUCCESS_STATUSES:
        payment = mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)
    elif status == 'canceled':
        Payment.objects.filter(pk=payment.pk, status__in=OPEN_STATUSES).update(
            status=Payment.Status.CANCELED, updated_at=timezone.now()
        )
        payment.refresh_from_db()
    payment._provider_data = _provider_data(payment, intent)  # noqa: SLF001
    return payment


def mark_payment_succeeded(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    """Record a successful charge. Confirms the booking only if it is still payable;
    otherwise refunds in full automatically (late payment after cancel/expiry)."""
    from bookings.services import transition

    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status in PAID_STATUSES:
            return payment
        if transaction_id:
            payment.transaction_id = transaction_id

        adapter = _get_gateway_adapter(payment.gateway)
        if hasattr(adapter, 'get_charge_settlement'):
            settlement = {}
            if not payment.transaction_id.startswith('pending-'):
                settlement = adapter.get_charge_settlement(payment.transaction_id) or {}
            payment.charge_id = settlement.get('charge_id') or payment.charge_id
            payment.payment_method_id = settlement.get('payment_method_id') or payment.payment_method_id
            # Never guess: with async capture Stripe may not have settled the charge yet.
            # Left blank, it is filled by charge.updated or re-fetched before payout.
            payment.settlement_currency = settlement.get('settlement_currency') or ''
            payment.settlement_amount = settlement.get('settlement_amount')
            payment.exchange_rate = settlement.get('exchange_rate')
        else:  # a gateway without FX settles in the charge currency
            payment.settlement_currency = payment.currency
            payment.settlement_amount = payment.amount
            payment.exchange_rate = None
        payment.status = Payment.Status.SUCCEEDED
        payment.captured_at = payment.captured_at or timezone.now()
        payment.save()

        if booking.status in Booking.PAYABLE_STATUSES or booking.status in (Booking.Status.CREATED, Booking.Status.HELD):
            transition(booking.id, Booking.Status.CONFIRMED, actor_role='system', reason='payment succeeded',
                       metadata={'payment_id': payment.id})
            _schedule_deposit(booking, payment)
            late = False
        else:
            late = True

    if late:
        logger.warning('Payment %s succeeded for non-payable booking %s (%s); refunding.', payment.id,
                       booking.id, booking.status)
        payment = refund_payment(payment=payment, amount=None, reason=Refund.Reason.LATE_PAYMENT,
                                 idempotency_key=f'refund-payment-{payment.id}-late')
        Payment.objects.filter(pk=payment.pk).update(payout_status=Payment.PayoutStatus.NOT_DUE)
        payment = Payment.objects.get(pk=payment.pk)
        if payment.refunded_amount >= payment.amount:  # else it is retried and the renter told then
            _notify(payment.customer, 'refund_issued', booking_id=booking.id, amount=str(payment.amount),
                    currency=payment.currency)
        return payment

    _notify(payment.customer, 'payment_succeeded', booking_id=payment.booking_id, amount=str(payment.amount),
            currency=payment.currency)
    org = payment.organization
    if org and org.owner_id:
        from bookings.services import local_day

        trip = payment.booking
        from messaging.services import post_booking_message

        post_booking_message(trip)
        _notify(org.owner, 'owner_booking_confirmed', booking_id=payment.booking_id,
                amount=str(payment.host_payout_amount), currency=payment.currency,
                vehicle_name=trip.vehicle.name, start_date=local_day(trip.vehicle, trip.start_at),
                end_date=local_day(trip.vehicle, trip.end_at))
    return payment


def mark_payment_failed(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        # Only an open payment can fail: a late decline of an earlier card (webhooks arrive out of order) never
        # undoes a held, paid or cancelled one.
        if payment.status not in OPEN_STATUSES:
            return payment
        if transaction_id:
            payment.transaction_id = transaction_id
        payment.status = Payment.Status.FAILED
        payment.save(update_fields=['transaction_id', 'status', 'updated_at'])
    _notify(payment.customer, 'payment_failed', booking_id=payment.booking_id)
    return payment


def _cancel_intent(payment: Payment) -> bool:
    """Cancel one open payment's intent at the gateway and mark it CANCELED.
    Returns True if the intent turned out to have succeeded instead (the caller
    records it). Re-raises if the intent can be neither cancelled nor settled yet
    (e.g. still processing)."""
    if payment.transaction_id.startswith('pending-'):
        Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.CANCELED, updated_at=timezone.now())
        return False
    adapter = _get_gateway_adapter(payment.gateway)
    try:
        adapter.cancel_intent(payment.transaction_id, idempotency_key=f'cancel-payment-{payment.id}')
        Payment.objects.filter(pk=payment.pk, status__in=(*OPEN_STATUSES, *HOLD_STATUSES)).update(
            status=Payment.Status.CANCELED, updated_at=timezone.now()
        )
        return False
    except Exception:  # noqa: BLE001 - cancel fails if the intent already succeeded/processing
        intent = adapter.retrieve_intent(payment.transaction_id)
        status = (intent.get('status') or '').lower()
        if status in SUCCESS_STATUSES:
            return True
        if status == 'canceled':
            Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.CANCELED, updated_at=timezone.now())
            return False
        raise


def cancel_pending_payments(booking: Booking) -> list[Payment]:
    """Cancel every open PaymentIntent for a booking at the gateway, including
    declined ones (Stripe keeps those payable with another card) and card holds
    (cancelling a held intent releases the hold at the bank; nothing is charged).

    Returns payments found to have SUCCEEDED in the meantime (caller decides; they
    are refunded automatically once the booking is no longer payable)."""
    return [p for p in Payment.objects.filter(booking=booking, status__in=(*OPEN_STATUSES, *HOLD_STATUSES))
            if _cancel_intent(p)]


# ---------------------------------------------------------------------------
# Card hold
# ---------------------------------------------------------------------------
CHECK_WORDS = {'license': "your driver's license is checked", 'insurance': 'your insurance is checked'}


def charge_words(amount: str, waits: list[str]) -> str:
    """What really happens to the card, from what the booking still waits for (owner, license, insurance)."""
    checks = ' and '.join(CHECK_WORDS[w] for w in waits if w in CHECK_WORDS)
    if 'owner' in waits:
        return f'We hold {amount} now. You are charged only when the owner approves' + (
            f' and {checks}.' if checks else '.')
    if checks:
        return f'We hold {amount} now and charge it once {checks}. No owner approval is needed.'
    return f'We charge {amount} when you pay. Your booking is confirmed straight away.'


def hold_text(booking, waits: list[str] | None = None) -> str:
    """The sentence shown above the Pay button (and in the card-step email). `waits` is given for a price preview
    (no booking yet); for a booking it is read from the booking."""
    from notifications.emails import money_text
    from trips.eligibility import awaiting

    if waits is None:
        waits = awaiting(booking)
    return charge_words(money_text(booking.currency, booking.total_amount), waits)


def mark_payment_authorized(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    """The bank authorized the card: hold the booking (HELD) until it is approved, then charge it.
    If the booking can no longer be held (cancelled or expired meanwhile), the hold is released at once."""
    from bookings.services import approval_deadline, transition

    release = False
    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status in PAID_STATUSES or payment.status in HOLD_STATUSES:
            return payment
        if transaction_id:
            payment.transaction_id = transaction_id
        now = timezone.now()
        payment.status = Payment.Status.AUTHORIZED
        payment.authorized_at = now
        payment.save(update_fields=['transaction_id', 'status', 'authorized_at', 'updated_at'])
        if booking.status in Booking.PAYABLE_STATUSES or booking.status == Booking.Status.CREATED:
            transition(booking.id, Booking.Status.HELD, actor_role='system', reason='card held',
                       metadata={'payment_id': payment.id}, held_at=now, expires_at=approval_deadline(booking, now))
        else:
            release = True

    if release:
        logger.warning('Card held for non-payable booking %s (%s); releasing.', booking.id, booking.status)
        if _cancel_intent(payment):  # it was charged after all: refunded in full as a late payment
            return mark_payment_succeeded(payment=payment)
        return Payment.objects.get(pk=payment.pk)

    booking.refresh_from_db()
    _notify_held(booking, payment)
    capture_held_booking(booking.id)
    return Payment.objects.get(pk=payment.pk)


def _notify_held(booking: Booking, payment: Payment) -> None:
    from bookings.services import local_day, local_time_text
    from trips.eligibility import awaiting

    waits = awaiting(booking)
    if not waits:
        return  # charged straight away: the confirmation email follows
    context = {'booking_id': booking.id, 'vehicle_name': booking.vehicle.name,
               'start_date': local_day(booking.vehicle, booking.start_at),
               'end_date': local_day(booking.vehicle, booking.end_at), 'amount': str(payment.amount),
               'currency': payment.currency, 'waiting_for': ', '.join(WAIT_WORDS[w] for w in waits),
               'deadline': local_time_text(booking.vehicle, booking.expires_at) if booking.expires_at else 'soon'}
    _notify(booking.user, 'booking_held', **context)
    org = booking.vehicle.organization
    if org and org.owner_id:
        _notify(org.owner, 'owner_booking_request' if 'owner' in waits else 'owner_booking_held', **context)
        from messaging.services import post_booking_message

        post_booking_message(booking)
    if 'license' in waits or 'insurance' in waits:
        docs = ' and '.join({'license': "driver's license", 'insurance': 'insurance proof'}[w]
                            for w in waits if w in ('license', 'insurance'))
        alert_admins('Documents to review before a card hold expires',
                     f"The renter's {docs} waits for review. Approve or reject it before the card hold ends, "
                     "or the booking expires.", booking_id=booking.id)


WAIT_WORDS = {'owner': "the owner's approval", 'license': "your driver's license check",
              'insurance': 'your insurance check'}


def capture_held_booking(booking_id) -> Payment | None:
    """Charge the held card once owner, license and insurance are all approved. Safe to call any time
    (hooks on every approval, the expiry sweep); returns the charged payment or None."""
    from bookings.services import transition
    from trips.eligibility import awaiting

    with transaction.atomic():
        booking = Booking.objects.select_for_update(of=('self',)).select_related('vehicle').get(pk=booking_id)
        if booking.status != Booking.Status.HELD or awaiting(booking):
            return None
        if booking.expires_at and booking.expires_at <= timezone.now():
            return None  # approved too late: the renter was promised the hold is released, never charged
        payment = Payment.objects.select_for_update().filter(booking=booking, status__in=HOLD_STATUSES).first()
        if payment is None:
            return None
        adapter = _get_gateway_adapter(payment.gateway)
        try:
            adapter.capture_intent(payment.transaction_id, idempotency_key=f'capture-payment-{payment.id}')
        except Exception as exc:  # noqa: BLE001 - e.g. the hold expired at the bank
            status = (adapter.retrieve_intent(payment.transaction_id).get('status') or '').lower()
            if status == 'canceled':
                Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.CANCELED, updated_at=timezone.now())
                transition(booking.id, Booking.Status.EXPIRED, actor_role='system',
                           reason='card hold expired at the bank')
                transaction.on_commit(lambda: _notify(booking.user, 'booking_hold_expired', booking_id=booking.id,
                                                      vehicle_name=booking.vehicle.name))
                return None
            if status not in SUCCESS_STATUSES:
                logger.exception('Capture failed for payment %s; retried on the next sweep', payment.id)
                alert_admins('Could not charge a held card', f'Payment {payment.id}: {exc}', payment_id=payment.id)
                return None
        return mark_payment_succeeded(payment=payment)


def on_license_decided(user, approved: bool) -> None:
    """An admin decided a driver's license: charge the renter's held self-drive bookings that are now fully
    approved, or release them if the license was refused."""
    held = Booking.objects.filter(user=user, status=Booking.Status.HELD, vehicle__drive_mode='self_drive')
    for booking_id in list(held.values_list('id', flat=True)):
        if approved:
            capture_held_booking(booking_id)
        else:
            release_booking_hold(booking_id, to_status=Booking.Status.DECLINED,
                                 reason="the driver's license was not approved")


def on_insurance_decided(booking_id, verified: bool) -> None:
    """An admin decided the renter's insurance proof for one booking."""
    if verified:
        capture_held_booking(booking_id)
    else:
        release_booking_hold(booking_id, to_status=Booking.Status.DECLINED,
                             reason='the insurance proof was not accepted')


def release_booking_hold(booking_id, *, to_status: str, reason: str, actor=None, actor_role: str = 'system',
                         event: str = 'booking_declined') -> Booking | None:
    """Refused or not answered in time: release the card hold and the dates. Nothing is charged."""
    from bookings.services import _notify as notify_booking
    from bookings.services import transition

    with transaction.atomic():
        booking = Booking.objects.select_for_update(of=('self',)).select_related('vehicle').get(pk=booking_id)
        if booking.status != Booking.Status.HELD:
            return None
        raced = cancel_pending_payments(booking)
        booking = transition(booking.id, to_status, actor=actor, actor_role=actor_role, reason=reason)
    for payment in raced:  # charged meanwhile: the booking is no longer payable, so it is refunded in full
        mark_payment_succeeded(payment=payment)
    notify_booking(booking.user, event, booking, reason=reason,
                   declined_by='owner' if actor_role == 'owner' else 'admin')
    return booking


# ---------------------------------------------------------------------------
# Refunds
# ---------------------------------------------------------------------------
# Refunds the platform issues on its own (not an admin at the keyboard): a failure
# at Stripe must not lose them, so they are recorded and retried.
AUTOMATIC_REFUND_REASONS = {Refund.Reason.CANCELLATION, Refund.Reason.LATE_PAYMENT, Refund.Reason.LISTING_SOLD}
REFUND_RETRY_DELAYS_MINUTES = (5, 15, 30, 60)  # then hourly
REFUND_ALERT_AFTER_ATTEMPTS = 3
# Stripe keeps idempotency keys for 24 hours; retrying with the same key after that
# could refund twice, so automatic retries stop and an admin takes over.
REFUND_RETRY_WINDOW = timedelta(hours=23)


def _outstanding_refunds(payment: Payment, exclude_pk=None) -> Decimal:
    """Refunds recorded but not through at Stripe: being retried, or waiting for an admin
    after automatic retries stopped. Payouts wait for them (the owner's share depends on
    them) and no new refund may go beyond them."""
    queryset = Refund.objects.filter(payment=payment, status=Refund.Status.FAILED)
    if exclude_pk:
        queryset = queryset.exclude(pk=exclude_pk)
    return sum((r.amount for r in queryset), Decimal('0'))


OK_REFUND_STATUSES = ('succeeded', 'pending', 'requires_action')


def _versioned(key: str, version: int) -> str:
    return key if not version else f'{key}-v{version}'


def _response_received(exc: Exception) -> bool:
    """True when Stripe answered with an error. Stripe saves that answer under the
    idempotency key and replays it for the same key, so the next try must check Stripe
    for an existing object and then use a new key. False when no response arrived (a
    timeout or network error): then the same key is the only safe retry."""
    if isinstance(exc, PaymentError):
        return True
    status = getattr(exc, 'http_status', None)
    # 409: another request with this key is still running at Stripe; keep the key.
    return status is not None and status != 409


def _find_stripe_refund(adapter, payment: Payment, refund: Refund) -> dict | None:
    """A refund an earlier try created at Stripe (tagged with our refund id)."""
    if not hasattr(adapter, 'list_refunds'):
        return None
    for found in adapter.list_refunds(payment_intent=payment.transaction_id):
        if (str((found.get('metadata') or {}).get('refund_id')) == str(refund.id)
                and (found.get('status') or '') in OK_REFUND_STATUSES):
            return found
    return None


def _reverse_once(adapter, transfer_id: str, amount: Decimal, *, tag: str, key: str, look_first: bool,
                  metadata: dict) -> dict:
    """One transfer reversal per tag. After a definite Stripe error (look_first) an earlier
    reversal is looked up before the new key is used, so nothing is reversed twice."""
    if look_first and hasattr(adapter, 'list_transfer_reversals'):
        for rev in adapter.list_transfer_reversals(transfer_id):
            if (rev.get('metadata') or {}).get('vrc_tag') == tag:
                return {'id': rev['id'], 'amount': _q(rev.get('amount') or amount)}
    rev = adapter.reverse_transfer(transfer_id, amount, idempotency_key=key, metadata={'vrc_tag': tag, **metadata})
    return {'id': rev.get('id', ''), 'amount': amount}


def _send_refund(payment: Payment, refund: Refund) -> None:
    """Refund at Stripe (unless Stripe already has it), then reverse the owner's share and
    record it. Raises on a gateway error; the caller records the failure."""
    adapter = _get_gateway_adapter(payment.gateway)
    if refund.stripe_refund_id:
        # Stripe already holds this refund (made in the dashboard, or linked by an admin):
        # never create another one, only finish the owner reversal and bookkeeping.
        result = {'id': refund.stripe_refund_id, 'status': 'succeeded'}
    else:
        result = _find_stripe_refund(adapter, payment, refund) if refund.key_version else None
        if result is None:
            result = adapter.refund_payment(
                payment.transaction_id, refund.amount,
                idempotency_key=_versioned(refund.idempotency_key, refund.key_version),
                metadata={'payment_id': str(payment.id), 'booking_id': str(payment.booking_id),
                          'reason': refund.reason, 'refund_id': str(refund.id)},
            )
    if (result.get('status') or '').lower() in ('failed', 'canceled'):
        raise PaymentError(f"Stripe refund {result.get('id', '')} {result.get('status')}")
    refund.stripe_refund_id = result.get('id', '')
    _apply_refund(adapter, payment, refund)


def _apply_refund(adapter, payment: Payment, refund: Refund) -> None:
    """A refund Stripe has made: reverse the owner's share if they were paid, and record it."""
    fully_refunded = payment.refunded_amount + refund.amount >= payment.amount
    if fully_refunded and not payment.payout_reference and payment.payout_attempts:
        # An earlier payout attempt may have created a transfer we never heard back
        # about. The payout will not run again (nothing is left to pay), so find that
        # transfer now and take all of it back.
        existing = _existing_transfer(adapter, payment)
        if existing is not None:
            adopted = _adopt_transfer(adapter, payment, existing, Decimal('0'),
                                      (existing.get('currency') or '').upper(),
                                      tag=f'refund-{refund.id}-adopt', version=refund.key_version)
            for field, value in adopted.items():
                setattr(payment, field, value)
            payment.payout_status = Payment.PayoutStatus.PAID

    # Proportional transfer reversal if the owner has already been paid (once per refund).
    if payment.payout_reference and payment.transfer_amount and not refund.reversal_id:
        # The owner's share of *this* refund, in the transfer currency. (Scaling
        # transfer_amount instead under-reverses after earlier partial refunds,
        # because transfer_amount already excludes them.)
        available = _q(payment.transfer_amount - payment.transfer_reversed_amount)
        owner_part = payment.host_payout_amount * refund.amount / payment.amount
        reversal = min(available, _q(_to_transfer_currency(payment, owner_part)))
        if reversal > 0:
            rev = _reverse_once(
                adapter, payment.payout_reference, reversal, tag=f'refund-{refund.id}',
                key=_versioned(f'{refund.idempotency_key}-reversal', refund.key_version),
                look_first=bool(refund.key_version),
                metadata={'payment_id': str(payment.id), 'refund_id': str(refund.id)},
            )
            refund.reversal_amount = rev['amount']
            refund.reversal_id = rev['id']
            payment.transfer_reversed_amount = _q(payment.transfer_reversed_amount + rev['amount'])

    refund.status = Refund.Status.SUCCEEDED
    refund.last_error = ''
    refund.next_retry_at = None
    refund.save()
    payment.refunded_amount = _q(payment.refunded_amount + refund.amount)
    payment.status = Payment.Status.REFUNDED if payment.refunded_amount >= payment.amount else Payment.Status.SUCCEEDED
    if payment.refunded_amount >= payment.amount and payment.payout_status != Payment.PayoutStatus.PAID:
        payment.payout_status = Payment.PayoutStatus.NOT_DUE
    payment.save()
    Booking.objects.filter(pk=payment.booking_id).update(refund_amount=payment.refunded_amount, updated_at=timezone.now())


def _record_refund_failure(refund: Refund, exc: Exception, *, schedule: bool = True) -> bool:
    """Count the failure and schedule the next retry. Returns True when admins should be alerted."""
    refund.attempts += 1
    refund.status = Refund.Status.FAILED
    refund.last_error = str(exc)[:2000]
    if _response_received(exc):
        refund.key_version += 1  # Stripe replays a saved error for the old key
    created = refund.created_at or timezone.now()
    delays = REFUND_RETRY_DELAYS_MINUTES
    delay = delays[refund.attempts - 1] if refund.attempts <= len(delays) else 60
    next_at = timezone.now() + timedelta(minutes=delay)
    gave_up = not schedule or next_at - created > REFUND_RETRY_WINDOW
    refund.next_retry_at = None if gave_up else next_at
    # stripe_refund_id is kept if Stripe made the refund and a later step (the owner
    # reversal) failed: the retry then only finishes that step, never refunds again.
    refund.save(update_fields=['attempts', 'status', 'last_error', 'key_version', 'next_retry_at',
                               'stripe_refund_id'])
    return schedule and (gave_up or refund.attempts == REFUND_ALERT_AFTER_ATTEMPTS)


def _past_retry_window(refund: Refund) -> bool:
    """Stripe keeps idempotency keys for 24h; we stop retrying at 23h."""
    return bool(refund.created_at) and timezone.now() - refund.created_at >= REFUND_RETRY_WINDOW


def _alert_refund_failure(refund: Refund) -> None:
    if refund.next_retry_at is None:
        subject = 'Automatic refund failed: needs manual review'
        tail = ('Automatic retries have stopped and the owner payout is on hold. Check the payment in the Stripe '
                'dashboard first: an earlier attempt may have gone through. Then resolve it in Admin > Refunds: '
                'link the existing Stripe refund, or retry.')
    else:
        subject = 'Automatic refund keeps failing'
        tail = f'It is retried automatically (next try {refund.next_retry_at:%Y-%m-%d %H:%M} UTC).'
    alert_admins(
        subject,
        f'Refund {refund.id} of {refund.amount} {refund.currency} on payment {refund.payment_id} '
        f'({refund.get_reason_display()}) failed {refund.attempts} times: {refund.last_error}. {tail}',
        refund_id=refund.id, payment_id=refund.payment_id,
    )


def refund_payment(*, payment: Payment, amount: Decimal | None = None, reason: str = Refund.Reason.ADMIN,
                   actor=None, note: str = '', idempotency_key: str | None = None) -> Payment:
    """Refund part or all of a payment and reverse the owner's transfer proportionally.

    Automatic refunds (cancellation, late payment, sold car) never raise for a Stripe
    failure: the refund is recorded as FAILED and retried by retry_failed_refunds.
    Admin refunds raise. If Stripe answered with an error nothing is recorded (the admin
    may try again); if Stripe did not answer, the refund may have gone through, so it is
    recorded and retried with the same key, and the admin is told not to refund again."""
    key = idempotency_key or f'refund-{uuid4()}'
    automatic = reason in AUTOMATIC_REFUND_REASONS
    alert = False
    no_answer = None
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        existing = Refund.objects.filter(idempotency_key=key).first()
        if existing and existing.status == Refund.Status.SUCCEEDED:
            return payment
        if existing and existing.status == Refund.Status.FAILED and existing.next_retry_at is not None:
            return payment  # already recorded and scheduled for retry
        if existing and existing.status == Refund.Status.FAILED and _past_retry_window(existing):
            return payment  # Stripe may have dropped the key: never resend (admins resolve it)
        if payment.status not in PAID_STATUSES:
            raise PaymentError('Only succeeded payments can be refunded.')
        remaining = _q(payment.amount - payment.refunded_amount - _outstanding_refunds(payment, exclude_pk=getattr(
            existing, 'pk', None)))
        if remaining <= 0:
            raise PaymentError('Cannot refund beyond booking amount.')
        refund_amount = remaining if amount is None else _q(amount)
        if refund_amount <= 0 or refund_amount > remaining:
            raise PaymentError('Cannot refund beyond booking amount.')

        refund = existing or Refund.objects.create(
            payment=payment, amount=refund_amount, currency=payment.currency, reason=reason, note=note,
            idempotency_key=key, created_by=actor if getattr(actor, 'is_authenticated', False) else None,
        )
        try:
            with transaction.atomic():
                _send_refund(payment, refund)
        except Exception as exc:  # noqa: BLE001 - kept and retried
            refunded_at_stripe = bool(refund.stripe_refund_id)
            if not automatic and _response_received(exc) and not refunded_at_stripe:
                raise  # Stripe said no before any refund was made: nothing to record
            logger.exception('Refund %s failed; will retry', refund.id)
            payment.refresh_from_db()
            alert = _record_refund_failure(refund, exc)
            if not automatic:
                no_answer = exc
    if alert:
        _alert_refund_failure(refund)
    if no_answer is not None:
        if refund.stripe_refund_id:
            message = ("The customer was refunded at Stripe, but reversing the owner's transfer failed. It is "
                       'recorded and retried automatically: do not refund again.')
        else:
            message = ('Stripe did not answer, so this refund may or may not have gone through. It is recorded '
                       'and retried automatically with the same key: do not refund again.')
        raise PaymentError(message) from no_answer
    if reason == Refund.Reason.ADMIN:
        _notify(payment.customer, 'refund_issued', booking_id=payment.booking_id, amount=str(refund_amount),
                currency=payment.currency)
    return payment


def _lock_refund(refund_id) -> tuple[Payment, Refund]:
    """Lock order everywhere: the payment row, then the refund row."""
    payment_id = Refund.objects.values_list('payment_id', flat=True).get(pk=refund_id)
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    return payment, Refund.objects.select_for_update().get(pk=refund_id)


def retry_refund(refund_id) -> Refund:
    """One scheduled retry of a failed refund (same key, or a new key after a definite error)."""
    alert = False
    with transaction.atomic():
        payment, refund = _lock_refund(refund_id)
        if refund.status != Refund.Status.FAILED or refund.next_retry_at is None:
            return refund
        if _past_retry_window(refund):
            # Late run (workers were down): Stripe may have dropped the key, and a resend
            # could refund twice if an earlier call went through. Stop and hand to admins.
            refund.next_retry_at = None
            refund.save(update_fields=['next_retry_at'])
            alert = True
        else:
            try:
                with transaction.atomic():
                    _send_refund(payment, refund)
            except Exception as exc:  # noqa: BLE001
                logger.warning('Retry of refund %s failed: %s', refund.id, exc)
                alert = _record_refund_failure(refund, exc)
    if alert:
        _alert_refund_failure(refund)
    elif refund.status == Refund.Status.SUCCEEDED:
        _notify(payment.customer, 'refund_issued', booking_id=payment.booking_id, amount=str(refund.amount),
                currency=payment.currency)
    return refund


def _audit_refund(actor, action: str, payment: Payment, refund: Refund, note: str) -> None:
    from adminops.models import AuditLog

    AuditLog.objects.create(actor=actor, action=action, object_type='booking', object_id=str(payment.booking_id),
                            after={'refund': str(refund.amount), 'status': refund.status}, reason=note[:4000],
                            metadata={
        'refund_id': refund.id, 'payment_id': payment.id, 'booking_id': payment.booking_id,
        'amount': str(refund.amount), 'currency': refund.currency, 'stripe_refund_id': refund.stripe_refund_id,
        'reversal_amount': str(refund.reversal_amount), 'note': note[:2000],
    })


def resolve_refund_by_retry(refund_id, *, actor, note: str = '') -> Refund:
    """Admin: retry a failed refund now. Checks Stripe for one an earlier try made before a
    new key is ever used. Audited."""
    failure = None
    with transaction.atomic():
        payment, refund = _lock_refund(refund_id)
        if refund.status != Refund.Status.FAILED:
            raise PaymentError('Only a failed refund can be retried.')
        if not refund.key_version and _past_retry_window(refund):
            refund.key_version = 1  # Stripe may have dropped the key: look up first, then a new key
        try:
            with transaction.atomic():
                _send_refund(payment, refund)
        except Exception as exc:  # noqa: BLE001
            failure = exc
            _record_refund_failure(refund, exc, schedule=False)
        else:
            _audit_refund(actor, 'refund: resolved by retry', payment, refund, note)
    if failure is not None:
        raise PaymentError(f'Stripe refund failed again: {failure}') from failure
    _notify(payment.customer, 'refund_issued', booking_id=payment.booking_id, amount=str(refund.amount),
            currency=payment.currency)
    return refund


def link_stripe_refund(refund_id, *, stripe_refund_id: str, actor, note: str = '') -> Refund:
    """Admin: a failed refund was in fact made at Stripe (an earlier try, or by hand in the
    dashboard). Record that Stripe refund instead of sending another one. Audited."""
    stripe_refund_id = (stripe_refund_id or '').strip()
    failure = None
    with transaction.atomic():
        payment, refund = _lock_refund(refund_id)
        if refund.status != Refund.Status.FAILED:
            raise PaymentError('Only a failed refund can be linked.')
        if not stripe_refund_id.startswith('re_'):
            raise PaymentError('Give the Stripe refund id (re_...).')
        recorded = Refund.objects.filter(stripe_refund_id=stripe_refund_id).exclude(pk=refund.pk).first()
        if recorded is not None:
            if (recorded.payment_id != payment.id or recorded.reason != Refund.Reason.STRIPE_DASHBOARD
                    or recorded.status != Refund.Status.SUCCEEDED):
                raise PaymentError('That Stripe refund is already recorded.')
            # Made by hand in the dashboard and already recorded (and the owner reversed) from
            # the webhook: close the failed refund against it. Nothing is sent or counted again.
            refund.status = Refund.Status.REPLACED
            refund.next_retry_at = None
            refund.note = f'{refund.note}\nReplaced by Stripe refund {stripe_refund_id} ({recorded.amount}).'.strip()
            refund.save(update_fields=['status', 'next_retry_at', 'note'])
            _audit_refund(actor, 'refund: linked to Stripe refund', payment, refund,
                          f'{note} (replaced by recorded dashboard refund {recorded.id})'.strip())
            return refund
        adapter = _get_gateway_adapter(payment.gateway)
        try:
            found = adapter.retrieve_refund(stripe_refund_id)
        except Exception as exc:  # noqa: BLE001
            raise PaymentError(f'Stripe refund {stripe_refund_id} not found: {exc}') from exc
        if found.get('payment_intent') != payment.transaction_id:
            raise PaymentError('That Stripe refund belongs to another payment.')
        if (found.get('status') or '') not in OK_REFUND_STATUSES:
            raise PaymentError(f"That Stripe refund is {found.get('status')}.")
        if (found.get('currency') or '').upper() != payment.currency.upper():
            raise PaymentError('That Stripe refund is in another currency.')
        amount = _q(found.get('amount') or 0)
        if amount <= 0 or amount > _q(payment.amount - payment.refunded_amount):
            raise PaymentError('That Stripe refund is more than is left on this payment.')
        refund.amount = amount
        refund.stripe_refund_id = stripe_refund_id
        refund.save(update_fields=['amount', 'stripe_refund_id'])
        try:
            with transaction.atomic():
                _apply_refund(adapter, payment, refund)
        except Exception as exc:  # noqa: BLE001 - recorded; retrying finishes the reversal only
            failure = exc
            _record_refund_failure(refund, exc, schedule=False)
            _audit_refund(actor, 'refund: linked to Stripe refund (owner reversal pending)', payment, refund, note)
        else:
            _audit_refund(actor, 'refund: linked to Stripe refund', payment, refund, note)
    if failure is not None:
        raise PaymentError(f"Linked, but the owner's transfer could not be reversed yet: {failure}. "
                           'Retry the refund to finish it (no new refund is sent).') from failure
    return refund


def refund_for_cancellation(booking: Booking, *, amount: Decimal, actor=None) -> Payment | None:
    """Apply the cancellation-policy refund and schedule the owner's share of anything kept."""
    payment = Payment.objects.filter(booking=booking, status__in=PAID_STATUSES).order_by('-id').first()
    if payment is None:
        return None
    if amount and amount > 0:
        payment = refund_payment(payment=payment, amount=amount, reason=Refund.Reason.CANCELLATION, actor=actor,
                                 idempotency_key=f'refund-booking-{booking.id}-cancel')
    payment.refresh_from_db()
    if payment.refunded_amount < payment.amount and payment.payout_status in (
        Payment.PayoutStatus.PENDING, Payment.PayoutStatus.FAILED
    ):
        # Owner keeps their share of a late-cancellation charge; paid 24h after the
        # trip would have ended (never at booking time).
        payment.payout_due_at = booking.end_at + timedelta(hours=settings.PAYOUT_DELAY_HOURS)
        payment.save(update_fields=['payout_due_at', 'updated_at'])
    return payment


# ---------------------------------------------------------------------------
# Payouts
# ---------------------------------------------------------------------------
def owner_share(payment: Payment) -> Decimal:
    """The owner's share in the charge currency after refunds that went through. Payouts never run while a
    refund is being retried (see payout_eligible_q), so only completed refunds reduce it."""
    if not payment.amount:
        return Decimal('0')
    kept_ratio = (payment.amount - payment.refunded_amount) / payment.amount
    return _q(payment.host_payout_amount * kept_ratio)


def payout_amounts(payment: Payment) -> tuple[Decimal, Decimal, str]:
    """(owner share in charge currency, transfer amount, transfer currency).

    Owner share shrinks with refunds. The transfer uses the settlement currency of
    the charge (e.g. a CAD charge settled in USD is transferred in USD at the
    charge's own exchange rate)."""
    if not payment.amount:
        return Decimal('0'), Decimal('0'), payment.currency
    share = owner_share(payment)
    return share, _q(_to_transfer_currency(payment, share)), payment.settlement_currency.upper()


def _to_transfer_currency(payment: Payment, amount: Decimal) -> Decimal:
    """Convert an amount in the charge currency to the settlement (transfer) currency.
    Raises if the settlement is not known yet (never guessed)."""
    if not payment.settlement_currency:
        raise PaymentError('Settlement currency is not known yet.')
    currency = payment.settlement_currency.upper()
    if currency == (payment.currency or '').upper():
        return amount
    if payment.exchange_rate:
        return amount * payment.exchange_rate
    if payment.settlement_amount:
        return amount * payment.settlement_amount / payment.amount
    raise PaymentError('Missing settlement data for currency conversion.')


def schedule_payout_after_completion(booking: Booking) -> None:
    due = timezone.now() + timedelta(hours=settings.PAYOUT_DELAY_HOURS)
    Payment.objects.filter(booking=booking, status__in=PAID_STATUSES, payout_due_at__isnull=True).update(
        payout_due_at=due, updated_at=timezone.now()
    )
    deposit = Deposit.objects.filter(booking=booking).first()
    if deposit and deposit.status in (Deposit.Status.SCHEDULED, Deposit.Status.AUTHORIZED):
        deposit.release_after = (booking.completed_at or timezone.now()) + timedelta(
            hours=settings.DAMAGE_CLAIM_WINDOW_HOURS
        )
        deposit.save(update_fields=['release_after', 'updated_at'])


def payout_eligible_q():
    return (
        Q(status__in=PAID_STATUSES)
        & Q(payout_due_at__lte=timezone.now())
        & Q(payout_hold=False)
        # A suspended owner's new payouts wait for an admin to release them (adminops/console.py).
        & Q(organization__owner__suspended_at__isnull=True)
        & ~Q(dispute_status=Payment.DisputeStatus.OPEN)
        & (Q(booking__status=Booking.Status.COMPLETED) | Q(booking__status=Booking.Status.CANCELLED))
        # Wait while any refund is unresolved (retrying, or waiting for an admin).
        & ~Q(pk__in=Refund.objects.filter(status=Refund.Status.FAILED).values('payment_id'))
    )


def claim_payout(payment_id) -> bool:
    """Atomically claim a payout for one worker. Stuck PROCESSING claims are
    retaken after 30 minutes (safe: the transfer idempotency key is stable)."""
    stale = timezone.now() - timedelta(minutes=30)
    claimable = Q(payout_status__in=[Payment.PayoutStatus.PENDING, Payment.PayoutStatus.FAILED]) | Q(
        payout_status=Payment.PayoutStatus.PROCESSING, payout_started_at__lt=stale
    )
    from django.db.models import F

    updated = Payment.objects.filter(payout_eligible_q(), claimable, pk=payment_id).update(
        payout_status=Payment.PayoutStatus.PROCESSING,
        payout_started_at=timezone.now(),
        payout_attempts=F('payout_attempts') + 1,
        updated_at=timezone.now(),
    )
    return updated == 1


SETTLEMENT_HOLD_REASON = 'Waiting for Stripe settlement'


def _payout_key(payment: Payment, share: Decimal) -> str:
    """Stable while the amount is unchanged; a new key once a refund changes it
    (Stripe rejects a reused key with a different amount). A retry looks up any
    existing transfer before a new key is ever used."""
    base = f'payout-{payment.id}' if share == _q(payment.host_payout_amount) else f'payout-{payment.id}-{to_minor(share)}'
    return _versioned(base, payment.payout_key_version)  # new key after a definite Stripe error


def _existing_transfer(adapter, payment: Payment) -> dict | None:
    if not hasattr(adapter, 'list_transfers'):
        return None
    found = [t for t in adapter.list_transfers(transfer_group=f'booking-{payment.booking_id}')
             if str((t.get('metadata') or {}).get('payment_id')) == str(payment.id)]
    if len(found) > 1:
        raise PaymentError(f'{len(found)} transfers already exist for payment {payment.id}; check Stripe.')
    return found[0] if found else None


def _adopt_transfer(adapter, payment: Payment, transfer: dict, amount: Decimal, currency: str, *,
                    tag: str | None = None, version: int | None = None) -> dict:
    """Record a transfer an earlier attempt created, and reverse what it overpaid
    (the owner's share dropped after a refund). Never sends another transfer."""
    sent = _q(transfer['amount'])
    sent_currency = (transfer.get('currency') or '').upper()
    already_reversed = _q(transfer.get('amount_reversed') or 0)
    if sent_currency != currency:
        alert_admins('Payout currency mismatch', f'Payment {payment.id}: transfer {transfer["id"]} was sent in '
                     f'{sent_currency}, expected {currency}. Recorded as is; check it in Stripe.', payment_id=payment.id)
        excess = Decimal('0')
    else:
        excess = _q(sent - already_reversed - amount)
    if excess > 0:
        version = payment.payout_key_version if version is None else version
        tag = tag or f'payout-{payment.id}-adjust-{to_minor(amount)}'
        # amount_reversed above already counts an earlier adjustment, so this never doubles.
        _reverse_once(adapter, transfer['id'], excess, tag=tag,
                      key=_versioned(f'payout-{payment.id}-adjust-{to_minor(amount)}', version),
                      look_first=bool(version), metadata={'payment_id': str(payment.id)})
        already_reversed = _q(already_reversed + excess)
    elif excess < 0:
        alert_admins('Owner underpaid', f'Payment {payment.id}: transfer {transfer["id"]} sent {sent} {sent_currency}, '
                     f'owner is owed {amount} {currency}. No second transfer was sent; settle it by hand.',
                     payment_id=payment.id)
    return {'payout_reference': transfer['id'], 'transfer_amount': sent, 'transfer_currency': sent_currency,
            'transfer_reversed_amount': already_reversed}


def refresh_settlement(payment: Payment) -> bool:
    """Make sure the charge's settlement (currency, amount, rate) is known, asking
    Stripe if it is not. Returns True when known. Releases a settlement hold."""
    if not payment.settlement_currency:
        adapter = _get_gateway_adapter(payment.gateway)
        if not hasattr(adapter, 'get_charge_settlement') or payment.transaction_id.startswith('pending-'):
            return False
        data = adapter.get_charge_settlement(payment.transaction_id) or {}
        if not data.get('settlement_currency'):
            return False
        with transaction.atomic():
            locked = Payment.objects.select_for_update(of=('self',)).get(pk=payment.pk)
            if not locked.settlement_currency:
                locked.settlement_currency = data['settlement_currency'].upper()
                locked.settlement_amount = data.get('settlement_amount')
                locked.exchange_rate = data.get('exchange_rate')
                locked.charge_id = data.get('charge_id') or locked.charge_id
                locked.save(update_fields=['settlement_currency', 'settlement_amount', 'exchange_rate', 'charge_id',
                                           'updated_at'])
        for field in ('settlement_currency', 'settlement_amount', 'exchange_rate', 'charge_id'):
            setattr(payment, field, getattr(locked, field))
    if payment.payout_hold and payment.payout_hold_reason == SETTLEMENT_HOLD_REASON:
        Payment.objects.filter(pk=payment.pk, payout_hold_reason=SETTLEMENT_HOLD_REASON).update(
            payout_hold=False, payout_hold_reason='', updated_at=timezone.now()
        )
        payment.payout_hold, payment.payout_hold_reason = False, ''
    return True


def execute_payout(payment_id) -> Payment:
    """Send one claimed payout. The payment row stays locked through the Stripe call,
    so a refund arriving meanwhile waits, then sees the payout and reverses it
    (instead of the transfer going out at the old, larger amount)."""
    failure = None
    held = False
    with transaction.atomic():
        payment = (
            Payment.objects.select_for_update(of=('self',))
            .select_related('organization__payment_settings', 'booking')
            .get(pk=payment_id)
        )
        if payment.payout_status != Payment.PayoutStatus.PROCESSING:
            return payment  # a refund or another worker changed it after the claim
        if not refresh_settlement(payment):
            # Never guess the transfer currency: hold until Stripe reports the settlement.
            Payment.objects.filter(pk=payment.pk).update(
                payout_status=Payment.PayoutStatus.PENDING, payout_hold=True,
                payout_hold_reason=SETTLEMENT_HOLD_REASON, updated_at=timezone.now(),
            )
            held = True
        else:
            try:
                if _outstanding_refunds(payment) > 0:
                    # A refund started failing after the claim: wait for it (not a failure).
                    Payment.objects.filter(pk=payment.pk).update(payout_status=Payment.PayoutStatus.PENDING,
                                                                 updated_at=timezone.now())
                    return Payment.objects.get(pk=payment.pk)
                share, amount, currency = payout_amounts(payment)
                adapter = _get_gateway_adapter(payment.gateway)
                # A retry first looks for a transfer an earlier attempt may have created
                # (e.g. Stripe made it but the response was lost): never send a second one.
                existing = _existing_transfer(adapter, payment) if payment.payout_attempts > 1 else None
                if amount <= 0 and existing is None:
                    Payment.objects.filter(pk=payment.pk).update(payout_status=Payment.PayoutStatus.NOT_DUE,
                                                                 updated_at=timezone.now())
                    return Payment.objects.get(pk=payment.pk)
                if existing is not None:
                    paid = _adopt_transfer(adapter, payment, existing, max(amount, Decimal('0')), currency)
                else:
                    settings_obj = getattr(payment.organization, 'payment_settings', None)
                    if not settings_obj or not settings_obj.payouts_ready:
                        raise PaymentError("Owner's payout account is not enabled.")
                    result = adapter.transfer_to_host(
                        organization=payment.organization,
                        amount=amount,
                        currency=currency,
                        idempotency_key=_payout_key(payment, share),
                        source_transaction=payment.charge_id or None,
                        transfer_group=f'booking-{payment.booking_id}',
                        metadata={'payment_id': str(payment.id), 'booking_id': str(payment.booking_id)},
                    )
                    paid = {'payout_reference': result.get('id', ''), 'transfer_amount': amount,
                            'transfer_currency': currency}
            except Exception as exc:  # noqa: BLE001 - persist failure; the sweep retries
                failure = exc
            else:
                Payment.objects.filter(pk=payment.pk).update(
                    payout_status=Payment.PayoutStatus.PAID, payout_last_error='', updated_at=timezone.now(), **paid,
                )
    if held:
        alert_admins(
            'Payout held: settlement unknown',
            f'Payment {payment.id} (booking {payment.booking_id}, {payment.amount} {payment.currency}) has no '
            'settlement currency from Stripe yet. The payout is held and goes out once charge.updated arrives; '
            'check the charge in the Stripe dashboard if it does not.',
            payment_id=payment.id,
        )
        return Payment.objects.get(pk=payment.pk)
    if failure is not None:
        from django.db.models import F

        bump = {'payout_key_version': F('payout_key_version') + 1} if _response_received(failure) else {}
        Payment.objects.filter(pk=payment.pk).update(
            payout_status=Payment.PayoutStatus.FAILED, payout_last_error=str(failure)[:2000], updated_at=timezone.now(),
            **bump,
        )
        payment.refresh_from_db()
        if payment.payout_attempts >= 5:
            alert_admins('Owner payout keeps failing', f'Payment {payment.id}: {failure}', payment_id=payment.id)
        raise failure
    payment.refresh_from_db()
    org = payment.organization
    if org and org.owner_id:
        _notify(org.owner, 'payout_sent', booking_id=payment.booking_id, amount=str(amount), currency=currency)
    return payment


def hold_payout(payment: Payment, reason: str) -> None:
    Payment.objects.filter(pk=payment.pk).update(payout_hold=True, payout_hold_reason=reason[:200],
                                                 updated_at=timezone.now())


def release_payout_hold(payment: Payment) -> None:
    Payment.objects.filter(pk=payment.pk).update(payout_hold=False, payout_hold_reason='', updated_at=timezone.now())


# ---------------------------------------------------------------------------
# Deposits (separate manual-capture hold)
# ---------------------------------------------------------------------------
def _schedule_deposit(booking: Booking, payment: Payment) -> None:
    """Record the deposit hold for a confirmed booking. Inside the lead window (pickup within
    DEPOSIT_AUTH_LEAD_HOURS) the hold is placed at once, after the booking is saved; manage_deposits is the backup."""
    if not booking.deposit_amount or booking.deposit_amount <= 0:
        return
    deposit, _created = Deposit.objects.get_or_create(
        booking=booking,
        defaults={
            'user': booking.user,
            'amount': booking.deposit_amount,
            'currency': booking.currency,
            'payment': payment,
            'status': Deposit.Status.SCHEDULED,
            'authorize_after': booking.start_at - timedelta(hours=settings.DEPOSIT_AUTH_LEAD_HOURS),
        },
    )
    if deposit.status == Deposit.Status.SCHEDULED and deposit.authorize_after <= timezone.now():
        transaction.on_commit(lambda: place_deposit_now(deposit.pk))


def place_deposit_now(deposit_id) -> Deposit | None:
    """Place a scheduled hold now (locked, so a sweep running at the same moment cannot place it twice)."""
    with transaction.atomic():
        deposit = Deposit.objects.select_for_update(of=('self',)).select_related('booking', 'payment').filter(
            pk=deposit_id).first()
        if deposit is None or deposit.status != Deposit.Status.SCHEDULED or deposit.booking is None:
            return deposit
        if deposit.booking.status not in (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS):
            return deposit
        try:
            return authorize_deposit(deposit)
        except Exception as exc:  # noqa: BLE001 - never break the payment that confirmed the booking
            logger.exception('Deposit %s: could not place the hold at once', deposit_id)
            alert_admins('Deposit hold error (place)', f'Deposit {deposit_id} for booking {deposit.booking_id}: '
                         f'{exc}. The sweep will try again.', deposit_id=deposit_id)
            return deposit


def authorize_deposit(deposit: Deposit) -> Deposit:
    """Place (or re-place) the hold. Declines are recorded and both parties are told."""
    booking = deposit.booking
    payment = deposit.payment
    if booking is None or payment is None:
        return deposit
    customer_id = booking.user.stripe_customer_id
    if not customer_id and test_payments_active():
        customer_id = _get_gateway_adapter(payment.gateway).ensure_customer(user=booking.user)
    if not (customer_id and payment.payment_method_id):
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = 'No saved card for the deposit hold.'
        deposit.save(update_fields=['status', 'last_error', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    adapter = _get_gateway_adapter(payment.gateway)
    old_intent = deposit.payment_intent_id
    renewal = deposit.status == Deposit.Status.AUTHORIZED and bool(old_intent)
    deposit.attempts += 1
    try:
        intent = adapter.place_hold(
            amount=deposit.amount, currency=deposit.currency, customer_id=customer_id,
            payment_method_id=payment.payment_method_id,
            idempotency_key=f'deposit-{deposit.id}-hold-{deposit.attempts}',
            metadata={'kind': 'deposit', 'deposit_id': str(deposit.id), 'booking_id': str(booking.id)},
        )
    except Exception as exc:  # noqa: BLE001 - card declined / authentication required
        if renewal:
            return _renewal_failed(deposit, str(exc))
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = str(exc)[:2000]
        deposit.save(update_fields=['status', 'last_error', 'attempts', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    if intent.get('status') != 'requires_capture':
        if renewal:
            return _renewal_failed(deposit, f"Unexpected hold status: {intent.get('status')}")
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = f"Unexpected hold status: {intent.get('status')}"
        deposit.payment_intent_id = intent.get('id') or deposit.payment_intent_id
        deposit.save(update_fields=['status', 'last_error', 'payment_intent_id', 'attempts', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    first_hold = deposit.authorized_at is None
    deposit.status = Deposit.Status.AUTHORIZED
    deposit.payment_intent_id = intent['id']
    deposit.authorized_at = timezone.now()
    deposit.last_error = ''
    deposit.save()
    if first_hold:
        _notify(booking.user, 'deposit_held', booking_id=booking.id, amount=str(deposit.amount), currency=deposit.currency)
    if booking.status == Booking.Status.CONFIRMED:
        from trips.services import start_trip_if_ready

        start_trip_if_ready(booking)  # both sides may already have recorded the pickup
    if old_intent and old_intent != intent['id']:
        try:
            adapter.cancel_intent(old_intent, idempotency_key=f'deposit-{deposit.id}-release-{old_intent}')
        except Exception:  # noqa: BLE001 - old hold may already have expired
            logger.info('Old deposit hold %s could not be cancelled (likely expired).', old_intent)
    return deposit


def _renewal_failed(deposit: Deposit, error: str) -> Deposit:
    """A renewal was declined. The earlier hold stays on the card until the bank lets it lapse, so it is kept
    (a claim can still be decided against it). The renter is asked for another card, admins are alerted, and the
    owner is told only before pickup (after it, "do not hand over the car" is meaningless)."""
    deposit.last_error = f'Renewal declined, earlier hold kept: {error}'[:2000]
    deposit.save(update_fields=['last_error', 'attempts', 'updated_at'])
    _deposit_declined(deposit)
    return deposit


def _deposit_declined(deposit: Deposit) -> None:
    """A hold (first or re-authorization) failed: tell the renter, the owner and the admins."""
    booking = deposit.booking
    reauth = bool(deposit.authorized_at)
    _notify(booking.user, 'deposit_declined', booking_id=booking.id, amount=str(deposit.amount),
            currency=deposit.currency)
    org = booking.vehicle.organization
    if org and org.owner_id and booking.status == Booking.Status.CONFIRMED:
        _notify(org.owner, 'owner_deposit_declined', booking_id=booking.id)
    what = 'Deposit re-authorization failed' if reauth else 'Deposit hold declined'
    alert_admins(
        what,
        f'Booking {booking.id} ({booking.status}): the {deposit.amount} {deposit.currency} deposit hold could not be '
        f'{"renewed" if reauth else "placed"}: {deposit.last_error or "declined"}. '
        f'{"The earlier hold stays until the bank lets it lapse; then the car may be out without one. " if reauth else ""}'
        f'Contact the renter and owner.',
        deposit_id=deposit.id, booking_id=booking.id,
    )


def release_deposit(deposit: Deposit) -> Deposit:
    if deposit.status == Deposit.Status.AUTHORIZED and deposit.payment_intent_id:
        adapter = _get_gateway_adapter(deposit.payment.gateway if deposit.payment else Payment.Gateway.STRIPE)
        adapter.cancel_intent(deposit.payment_intent_id, idempotency_key=f'deposit-{deposit.id}-release')
        deposit.status = Deposit.Status.RELEASED
        deposit.is_released = True
        if deposit.booking_id:
            _notify(deposit.booking.user, 'deposit_released', booking_id=deposit.booking_id, amount=str(deposit.amount),
                    currency=deposit.currency)
    elif deposit.status in (Deposit.Status.SCHEDULED, Deposit.Status.FAILED):
        if deposit.status == Deposit.Status.FAILED and deposit.payment_intent_id:
            # A failed re-authorization can leave the earlier hold in place: let it go.
            try:
                adapter = _get_gateway_adapter(deposit.payment.gateway if deposit.payment else Payment.Gateway.STRIPE)
                adapter.cancel_intent(deposit.payment_intent_id, idempotency_key=f'deposit-{deposit.id}-release')
            except Exception:  # noqa: BLE001 - it may already have expired
                logger.info('Earlier deposit hold %s could not be cancelled.', deposit.payment_intent_id)
        deposit.status = Deposit.Status.CANCELED
    deposit.save()
    return deposit


def release_deposit_for_booking(booking: Booking) -> None:
    deposit = Deposit.objects.filter(booking=booking).first()
    if deposit and deposit.status in (Deposit.Status.SCHEDULED, Deposit.Status.AUTHORIZED, Deposit.Status.FAILED):
        release_deposit(deposit)


def replace_deposit_card(booking: Booking, *, user, payment_method_id: str) -> Deposit:
    """The renter gives another card after a failed deposit hold. The hold is tried again at once, up to the
    pickup time."""
    if booking.user_id != getattr(user, 'id', None):
        raise PaymentError('Only the renter can change the card for the deposit.')
    if not payment_method_id:
        raise PaymentError('Choose a card.')
    with transaction.atomic():
        deposit = Deposit.objects.select_for_update(of=('self',)).select_related('booking', 'payment').filter(
            booking=booking).first()
        if deposit is None or deposit.status not in (Deposit.Status.FAILED, Deposit.Status.SCHEDULED):
            raise PaymentError('The deposit does not need another card.')
        if booking.status != Booking.Status.CONFIRMED or timezone.now() >= booking.start_at:
            raise PaymentError('The pickup time has passed. Contact the owner or support.')
        if deposit.payment is None:
            raise PaymentError('There is no payment to attach the card to.')
        Payment.objects.filter(pk=deposit.payment_id).update(payment_method_id=payment_method_id,
                                                             updated_at=timezone.now())
        deposit.payment.payment_method_id = payment_method_id
        deposit.status = Deposit.Status.SCHEDULED
        deposit.authorize_after = timezone.now()
        deposit.last_error = ''
        deposit.save(update_fields=['status', 'authorize_after', 'last_error', 'updated_at'])
    return place_deposit_now(deposit.pk)


def deposit_missing_at_pickup(booking: Booking) -> bool:
    """The pickup time came and the deposit hold is still not in place: the owner may cancel without penalty."""
    if not booking.deposit_amount or booking.deposit_amount <= 0:
        return False
    deposit = Deposit.objects.filter(booking=booking).first()
    held = deposit is not None and deposit.status == Deposit.Status.AUTHORIZED
    return booking.status == Booking.Status.CONFIRMED and timezone.now() >= booking.start_at and not held


def capture_deposit(deposit: Deposit, *, amount: Decimal, approved_by) -> Deposit:
    with transaction.atomic():
        deposit = Deposit.objects.select_for_update().get(pk=deposit.pk)
        if deposit.status != Deposit.Status.AUTHORIZED:
            raise PaymentError('Only an authorized deposit can be captured.')
        amount = _q(amount)
        if amount <= 0 or amount > deposit.amount:
            raise PaymentError('Capture amount must be between 0 and the deposit amount.')
        adapter = _get_gateway_adapter(deposit.payment.gateway if deposit.payment else Payment.Gateway.STRIPE)
        adapter.capture_hold(deposit.payment_intent_id, amount=amount, idempotency_key=f'deposit-{deposit.id}-capture')
        deposit.status = Deposit.Status.CAPTURED
        deposit.captured_amount = amount
        deposit.capture_approved_by = approved_by
        deposit.save()
    return deposit


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------
def register_webhook_event(*, provider: str, event_id: str, event_type: str, payload: dict):
    """Create or fetch the event row. Returns (event, already_processed).

    Only events already marked processed are skipped; a failed attempt can be
    retried by the provider. Must be called inside the processing transaction,
    because it locks the row so concurrent deliveries are processed once."""
    event, _created = PaymentWebhookEvent.objects.get_or_create(
        provider=provider, event_id=event_id,
        defaults={'event_type': event_type, 'payload': payload, 'processed': False},
    )
    event = PaymentWebhookEvent.objects.select_for_update().get(pk=event.pk)
    return event, event.processed


def complete_webhook_event(*, event: PaymentWebhookEvent, payment: Payment | None = None) -> None:
    event.payment = payment
    event.processed = True
    event.processed_at = timezone.now()
    event.attempts += 1
    event.last_error = ''
    event.save(update_fields=['payment', 'processed', 'processed_at', 'attempts', 'last_error'])


def record_webhook_failure(*, provider: str, event_id: str, event_type: str, error: str) -> None:
    try:
        with transaction.atomic():
            event, _ = PaymentWebhookEvent.objects.get_or_create(
                provider=provider, event_id=event_id, defaults={'event_type': event_type}
            )
            from django.db.models import F

            PaymentWebhookEvent.objects.filter(pk=event.pk, processed=False).update(
                attempts=F('attempts') + 1, last_error=error[:2000]
            )
    except Exception:  # noqa: BLE001
        logger.exception('Could not record webhook failure for %s', event_id)


def process_stripe_account_event(event: dict) -> str:
    """A verified Accounts v2 thin event: find the owner's account and re-read it from Stripe."""
    from .connect import refresh_stripe_account

    event_type = event.get('type') or ''
    if not event_type.startswith('v2.core.account'):
        return 'ignored'
    related = event.get('related_object') or {}
    account_id = related.get('id') if related.get('type') == 'v2.core.account' else None
    if not account_id and event_type == 'v2.core.account_link.returned':
        account_id = _get_gateway_adapter('stripe').retrieve_event_account_id(event.get('id') or '')
    if not account_id:
        return 'ignored'
    refresh_stripe_account(account_id)
    return 'processed'


def process_stripe_event(event: dict) -> tuple[str, Payment | None]:
    """Handle one verified Stripe event. Runs inside the webhook transaction."""
    from .connect import refresh_stripe_account

    event_type = event.get('type') or ''
    obj = (event.get('data') or {}).get('object') or {}

    if event_type == 'account.updated':
        # v2 accounts still send this v1 event; its payload is a v1 view, so re-read Stripe.
        refresh_stripe_account(obj.get('id') or '')
        return 'processed', None

    if event_type == 'payout.failed':
        account_id = event.get('account') or ''
        settings_obj = OrganizationPaymentSettings.objects.filter(stripe_account_id=account_id).first()
        message = f"{obj.get('failure_code') or ''} {obj.get('failure_message') or ''}".strip() or 'payout failed'
        if settings_obj:
            settings_obj.last_payout_failure = message[:2000]
            settings_obj.save(update_fields=['last_payout_failure', 'updated_at'])
            owner = settings_obj.organization.owner
            _notify(owner, 'owner_payout_failed', reason=message)
        alert_admins('Owner bank payout failed', f'Account {account_id}: {message}', account=account_id)
        return 'processed', None

    if event_type.startswith('charge.dispute.'):
        return _handle_dispute(event_type, obj)

    if event_type in ('refund.created', 'refund.updated', 'refund.failed', 'charge.refund.updated'):
        return _handle_refund_update(obj)

    if event_type.startswith('payment_intent.'):
        intent_id = obj.get('id')
        if not intent_id:
            return 'malformed', None
        metadata = obj.get('metadata') or {}
        if metadata.get('kind') == 'deposit':
            _handle_deposit_intent(event_type, obj)
            return 'processed', None
        payment = Payment.objects.filter(transaction_id=intent_id).first()
        if payment is None:
            return 'not_found', None
        if event_type == 'payment_intent.amount_capturable_updated':
            payment = mark_payment_authorized(payment=payment, transaction_id=intent_id)
        elif event_type == 'payment_intent.succeeded':
            payment = mark_payment_succeeded(payment=payment, transaction_id=intent_id)
        elif event_type == 'payment_intent.payment_failed':
            payment = mark_payment_failed(payment=payment, transaction_id=intent_id)
        elif event_type == 'payment_intent.canceled':
            was_held = payment.status in HOLD_STATUSES
            Payment.objects.filter(pk=payment.pk, status__in=(Payment.Status.PENDING, *HOLD_STATUSES)).update(
                status=Payment.Status.CANCELED, updated_at=timezone.now()
            )
            if was_held:  # the bank or Stripe dropped the hold: free the dates
                release_booking_hold(payment.booking_id, to_status=Booking.Status.EXPIRED,
                                     reason='card hold expired at the bank', event='booking_hold_expired')
        return 'processed', payment

    if event_type in ('charge.succeeded', 'charge.updated'):
        # With async capture the balance transaction (settlement) arrives after
        # payment_intent.succeeded; charge.updated reports it.
        query = Q(charge_id=obj.get('id') or '-')
        if obj.get('payment_intent'):
            query |= Q(transaction_id=obj['payment_intent'])
        payment = Payment.objects.filter(query, status__in=PAID_STATUSES).first()
        if payment is None:
            return 'not_found', None
        refresh_settlement(payment)
        return 'processed', payment

    if event_type == 'charge.failed':
        intent_id = obj.get('payment_intent')
        payment = Payment.objects.filter(transaction_id=intent_id).first() if intent_id else None
        if payment:
            payment = mark_payment_failed(payment=payment, transaction_id=intent_id)
        return 'processed', payment

    return 'ignored', None


def _payment_for_charge(obj: dict) -> Payment | None:
    charge_id = obj.get('charge') or ''
    intent_id = obj.get('payment_intent') or ''
    query = Q()
    if charge_id:
        query |= Q(charge_id=charge_id)
    if intent_id:
        query |= Q(transaction_id=intent_id)
    return Payment.objects.filter(query).first() if query else None


def _handle_dispute(event_type: str, obj: dict):
    payment = _payment_for_charge(obj)
    if payment is None:
        alert_admins('Dispute for unknown charge', f"Dispute {obj.get('id')}", dispute=obj.get('id'))
        return 'not_found', None
    from .gateways.stripe import from_minor

    dispute, _ = Dispute.objects.update_or_create(
        stripe_dispute_id=obj.get('id') or f'unknown-{uuid4()}',
        defaults={
            'payment': payment,
            'amount': from_minor(obj.get('amount')),
            'currency': (obj.get('currency') or '').upper(),
            'reason': obj.get('reason') or '',
            'status': obj.get('status') or '',
        },
    )
    if event_type == 'charge.dispute.created' or (event_type == 'charge.dispute.updated' and dispute.status not in ('won', 'lost')):
        payment.dispute_status = Payment.DisputeStatus.OPEN
        payment.payout_hold = True
        payment.payout_hold_reason = 'Payment disputed'
        payment.save(update_fields=['dispute_status', 'payout_hold', 'payout_hold_reason', 'updated_at'])
        if event_type == 'charge.dispute.created':
            alert_admins(
                'Payment disputed: payout paused',
                f'Payment {payment.id} for booking {payment.booking_id} was disputed ({dispute.reason}). '
                f'Payout status: {payment.payout_status}.',
                payment_id=payment.id,
            )
    elif event_type == 'charge.dispute.closed':
        won = dispute.status == 'won'
        payment.dispute_status = Payment.DisputeStatus.WON if won else Payment.DisputeStatus.LOST
        if won and payment.payout_hold_reason == 'Payment disputed':
            payment.payout_hold = False
            payment.payout_hold_reason = ''
        elif not won:
            payment.payout_hold_reason = 'Dispute lost'
        payment.save(update_fields=['dispute_status', 'payout_hold', 'payout_hold_reason', 'updated_at'])
        alert_admins(f'Dispute closed: {dispute.status}', f'Payment {payment.id}', payment_id=payment.id)
    return 'processed', payment


def reverse_owner_transfer_for_dispute(dispute: Dispute, *, actor, note: str = '') -> Dispute:
    """Admin action after a lost dispute: take back the owner's share of the disputed
    amount. Never automatic; audited; at most once per dispute."""
    from adminops.models import AuditLog
    from django.db.models import F

    failure = None
    with transaction.atomic():
        dispute = Dispute.objects.select_for_update().get(pk=dispute.pk)
        payment = Payment.objects.select_for_update().get(pk=dispute.payment_id)
        if dispute.status != 'lost':
            raise PaymentError('Only a lost dispute can be charged back to the owner.')
        if dispute.owner_reversed_at:
            raise PaymentError("The owner's transfer was already reversed for this dispute.")
        if not payment.payout_reference:
            raise PaymentError('The owner has not been paid for this booking, so there is nothing to reverse.')
        if dispute.currency and dispute.currency.upper() != payment.currency.upper():
            raise PaymentError('The dispute is in another currency than the charge; reverse it by hand in Stripe.')
        available = _q(payment.transfer_amount - payment.transfer_reversed_amount)
        disputed = min(_q(dispute.amount or 0), _q(payment.amount))
        owner_part = payment.host_payout_amount * disputed / payment.amount if payment.amount else Decimal('0')
        amount = min(available, _q(_to_transfer_currency(payment, owner_part)))
        if amount <= 0:
            raise PaymentError("Nothing is left of the owner's transfer to reverse.")
        adapter = _get_gateway_adapter(payment.gateway)
        try:
            reversal = _reverse_once(
                adapter, payment.payout_reference, amount, tag=f'dispute-{dispute.id}',
                key=_versioned(f'dispute-{dispute.id}-owner-reversal', dispute.reversal_key_version),
                look_first=bool(dispute.reversal_key_version),
                metadata={'payment_id': str(payment.id), 'dispute_id': str(dispute.id)},
            )
        except Exception as exc:  # noqa: BLE001
            failure = exc
        else:
            amount = reversal['amount']
            payment.transfer_reversed_amount = _q(payment.transfer_reversed_amount + amount)
            payment.save(update_fields=['transfer_reversed_amount', 'updated_at'])
            dispute.owner_reversal_amount = amount
            dispute.owner_reversal_id = reversal['id']
            dispute.owner_reversed_at = timezone.now()
            dispute.owner_reversed_by = actor
            dispute.save(update_fields=['owner_reversal_amount', 'owner_reversal_id', 'owner_reversed_at',
                                        'owner_reversed_by', 'updated_at'])
            AuditLog.objects.create(actor=actor, action='dispute: owner transfer reversed', object_type='booking',
                                    object_id=str(payment.booking_id), after={'reversed': str(amount)},
                                    reason=note[:4000], metadata={
                'dispute_id': dispute.id, 'payment_id': payment.id, 'booking_id': payment.booking_id,
                'disputed_amount': str(disputed), 'amount': str(amount), 'currency': payment.transfer_currency,
                'reversal_id': dispute.owner_reversal_id, 'note': note[:2000],
            })
    if failure is not None:
        if _response_received(failure):  # Stripe replays the saved error for the old key
            Dispute.objects.filter(pk=dispute.pk).update(reversal_key_version=F('reversal_key_version') + 1)
        raise PaymentError(f"Stripe could not reverse the owner's transfer: {failure}") from failure
    org = payment.organization
    if org and org.owner_id:
        _notify(org.owner, 'owner_transfer_reversed', booking_id=payment.booking_id, amount=str(amount),
                currency=payment.transfer_currency)
    return dispute


def _handle_refund_update(obj: dict):
    """refund.created / refund.updated / charge.refund.updated. Records refunds made in the
    Stripe dashboard (reversing the owner's share once), recovers our own refunds whose
    response was lost, and rolls back refunds Stripe reports as failed. The payment row is
    locked first, so an in-flight refund of ours is committed before we look."""
    from .gateways.stripe import from_minor

    stripe_id = obj.get('id') or ''
    amount = from_minor(obj.get('amount'))
    adapter_for_read = _get_gateway_adapter()
    if stripe_id and hasattr(adapter_for_read, 'retrieve_refund'):
        # Events can arrive late or out of order: act on what Stripe says now.
        current = adapter_for_read.retrieve_refund(stripe_id)
        obj = {**obj, 'status': current.get('status'), 'payment_intent': current.get('payment_intent'),
               'metadata': current.get('metadata') or {}, 'currency': current.get('currency') or obj.get('currency')}
        amount = _q(current.get('amount') or 0)
    status = (obj.get('status') or '').lower()
    payment = Payment.objects.filter(transaction_id=obj.get('payment_intent') or '').first()
    if payment is None:
        known = Refund.objects.filter(stripe_refund_id=stripe_id).select_related('payment').first()
        payment = known.payment if known else None
    if payment is None:
        return 'not_found', None
    alert = None
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        refund = Refund.objects.filter(stripe_refund_id=stripe_id).first()
        if refund is None:
            ours_id = str((obj.get('metadata') or {}).get('refund_id') or '')
            ours = Refund.objects.filter(pk=int(ours_id), payment=payment).first() if ours_id.isdigit() else None
            if ours is not None:
                if status in OK_REFUND_STATUSES and ours.status != Refund.Status.SUCCEEDED:
                    # Our refund went through but we never heard back: record it now.
                    ours.stripe_refund_id = stripe_id
                    ours.save(update_fields=['stripe_refund_id'])
                    try:
                        with transaction.atomic():
                            _apply_refund(_get_gateway_adapter(payment.gateway), payment, ours)
                    except Exception as exc:  # noqa: BLE001 - finished by the refund retry
                        _record_refund_failure(ours, exc)
                return 'processed', payment
            if status not in OK_REFUND_STATUSES:
                return 'ignored', payment
            refund = Refund.objects.create(
                payment=payment, amount=amount, currency=(obj.get('currency') or payment.currency).upper(),
                reason=Refund.Reason.STRIPE_DASHBOARD, idempotency_key=f'stripe-{stripe_id}',
                stripe_refund_id=stripe_id, note='Made in the Stripe dashboard',
            )
            try:
                with transaction.atomic():
                    _apply_refund(_get_gateway_adapter(payment.gateway), payment, refund)
            except Exception as exc:  # noqa: BLE001 - retried (reversal only; no new refund is sent)
                _record_refund_failure(refund, exc)
            refund.refresh_from_db()
            alert = ('Refund made in the Stripe dashboard',
                     f'Refund {stripe_id} of {amount} {refund.currency} on payment {payment.id} (booking '
                     f'{payment.booking_id}) was recorded. Owner transfer reversed: {refund.reversal_amount}.')
        elif status in ('failed', 'canceled') and refund.status != Refund.Status.FAILED:
            refund.status = Refund.Status.FAILED
            refund.last_error = obj.get('failure_reason') or status
            # Stripe's refund failed: a retry must send a new one (new key); the owner
            # reversal already made for it stays and is not repeated.
            refund.stripe_refund_id = ''
            refund.key_version += 1
            refund.next_retry_at = None
            refund.save(update_fields=['status', 'last_error', 'stripe_refund_id', 'key_version', 'next_retry_at'])
            payment.refunded_amount = max(Decimal('0'), _q(payment.refunded_amount - refund.amount))
            payment.status = Payment.Status.SUCCEEDED
            payment.save(update_fields=['refunded_amount', 'status', 'updated_at'])
            Booking.objects.filter(pk=payment.booking_id).update(refund_amount=payment.refunded_amount)
            alert = ('Refund failed', f'Refund {refund.id} on payment {payment.id}: {refund.last_error}')
    if alert:
        alert_admins(alert[0], alert[1], refund_id=refund.id, payment_id=payment.id)
    return 'processed', payment


def _handle_deposit_intent(event_type: str, obj: dict) -> None:
    deposit = Deposit.objects.filter(payment_intent_id=obj.get('id') or '').select_related('booking').first()
    if deposit is None:
        return
    if event_type == 'payment_intent.canceled' and deposit.status == Deposit.Status.AUTHORIZED:
        # Authorization expired at the bank: schedule a new hold if the car is still out.
        booking = deposit.booking
        if booking and booking.status in (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS):
            deposit.status = Deposit.Status.SCHEDULED
            deposit.authorize_after = timezone.now()
        else:
            deposit.status = Deposit.Status.RELEASED
            deposit.is_released = True
        deposit.save()


def fetch_gateway_status(*, payment: Payment) -> dict:
    adapter = _get_gateway_adapter(payment.gateway)
    return adapter.fetch_status(payment.transaction_id)


def sync_payment_with_gateway(payment: Payment) -> Payment:
    """If a pending payment has succeeded at Stripe, record it now (same path as a
    resumed checkout), so a late webhook never leaves a paid booking unconfirmed."""
    if payment.status == Payment.Status.PENDING and payment.gateway == Payment.Gateway.STRIPE:
        payment = _resume(payment)
        payment.refresh_from_db()
    return payment


__all__ = [
    'IntegrityError',
    'PaymentError',
    'alert_admins',
    'authorize_deposit',
    'cancel_pending_payments',
    'capture_held_booking',
    'hold_text',
    'mark_payment_authorized',
    'on_insurance_decided',
    'on_license_decided',
    'release_booking_hold',
    'capture_deposit',
    'claim_payout',
    'complete_webhook_event',
    'create_booking_payment',
    'execute_payout',
    'sync_payment_with_gateway',
    'hold_payout',
    'mark_payment_failed',
    'mark_payment_succeeded',
    'payout_amounts',
    'process_stripe_event',
    'refund_for_cancellation',
    'refund_payment',
    'refresh_settlement',
    'register_webhook_event',
    'release_deposit',
    'release_deposit_for_booking',
    'release_payout_hold',
    'schedule_payout_after_completion',
]
