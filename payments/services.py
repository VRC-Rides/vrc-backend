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

from .gateways.stripe import USABLE_INTENT_STATUSES, StripeGateway
from .models import Deposit, Dispute, OrganizationPaymentSettings, Payment, PaymentWebhookEvent, Refund

logger = logging.getLogger(__name__)

CENTS = Decimal('0.01')
SUCCESS_STATUSES = {'succeeded', 'paid', 'captured'}
PAID_STATUSES = (Payment.Status.SUCCEEDED, Payment.Status.REFUNDED)
# FAILED stays "open": after a decline Stripe keeps the intent payable with another card.
OPEN_STATUSES = (Payment.Status.PENDING, Payment.Status.FAILED)


def _q(value) -> Decimal:
    return Decimal(value).quantize(CENTS, rounding=ROUND_HALF_UP)


class PaymentError(ValueError):
    """Business-rule violation, safe to show to the user."""


def _get_gateway_adapter(gateway: str = Payment.Gateway.STRIPE):
    if gateway == Payment.Gateway.STRIPE:
        if not os.getenv('STRIPE_SECRET_KEY'):
            raise ImproperlyConfigured('STRIPE_SECRET_KEY is not configured.')
        return StripeGateway()
    if gateway == Payment.Gateway.RAZORPAY and settings.RAZORPAY_ENABLED:
        from .gateways.razorpay import RazorpayGateway

        return RazorpayGateway()
    raise ImproperlyConfigured(f'Unsupported gateway: {gateway}')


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
    for key in ('client_secret', 'publishable_key', 'status'):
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
                if existing.status in PAID_STATUSES:
                    return _resume(existing)
                # Not paid (e.g. the card was declined): same checks and resume rules as a
                # first attempt below, so the renter always gets a usable client_secret.

        if Payment.objects.filter(booking=booking, status__in=PAID_STATUSES).exists():
            raise PaymentError('This booking is already paid.')

        _check_payable(booking, customer)

        # At most one payable intent per booking: resume the newest open one (a declined
        # card leaves the intent open at Stripe) and cancel any other.
        keep = None
        for open_payment in Payment.objects.filter(booking=booking, status__in=OPEN_STATUSES).order_by('-id'):
            resumed = _resume(open_payment)
            if resumed.status in PAID_STATUSES:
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
        )
        payment.transaction_id = charge['id']
        payment.save(update_fields=['transaction_id', 'updated_at'])
        payment._provider_data = _provider_data(payment, charge)  # noqa: SLF001

    if (charge.get('status') or '').lower() in SUCCESS_STATUSES:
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
    if status in SUCCESS_STATUSES:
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
        payment.save()

        if booking.status in Booking.PAYABLE_STATUSES or booking.status == Booking.Status.CREATED:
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
        _notify(payment.customer, 'refund_issued', booking_id=booking.id, amount=str(payment.amount),
                currency=payment.currency)
        return Payment.objects.get(pk=payment.pk)

    _notify(payment.customer, 'payment_succeeded', booking_id=payment.booking_id, amount=str(payment.amount),
            currency=payment.currency)
    org = payment.organization
    if org and org.owner_id:
        _notify(org.owner, 'owner_booking_confirmed', booking_id=payment.booking_id,
                amount=str(payment.host_payout_amount), currency=payment.currency)
    return payment


def mark_payment_failed(*, payment: Payment, transaction_id: str | None = None) -> Payment:
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if payment.status in PAID_STATUSES:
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
        Payment.objects.filter(pk=payment.pk, status__in=OPEN_STATUSES).update(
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
    declined ones (Stripe keeps those payable with another card).

    Returns payments found to have SUCCEEDED in the meantime (caller decides; they
    are refunded automatically once the booking is no longer payable)."""
    return [p for p in Payment.objects.filter(booking=booking, status__in=OPEN_STATUSES) if _cancel_intent(p)]


# ---------------------------------------------------------------------------
# Refunds
# ---------------------------------------------------------------------------
def refund_payment(*, payment: Payment, amount: Decimal | None = None, reason: str = Refund.Reason.ADMIN,
                   actor=None, note: str = '', idempotency_key: str | None = None) -> Payment:
    """Refund part or all of a payment and reverse the owner's transfer proportionally."""
    key = idempotency_key or f'refund-{uuid4()}'
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        existing = Refund.objects.filter(idempotency_key=key).first()
        if existing and existing.status == Refund.Status.SUCCEEDED:
            return payment
        if payment.status not in PAID_STATUSES:
            raise PaymentError('Only succeeded payments can be refunded.')
        remaining = _q(payment.amount - payment.refunded_amount)
        if remaining <= 0:
            raise PaymentError('Cannot refund beyond booking amount.')
        refund_amount = remaining if amount is None else _q(amount)
        if refund_amount <= 0 or refund_amount > remaining:
            raise PaymentError('Cannot refund beyond booking amount.')

        refund = existing or Refund.objects.create(
            payment=payment, amount=refund_amount, currency=payment.currency, reason=reason, note=note,
            idempotency_key=key, created_by=actor if getattr(actor, 'is_authenticated', False) else None,
        )
        adapter = _get_gateway_adapter(payment.gateway)
        result = adapter.refund_payment(
            payment.transaction_id, refund_amount, idempotency_key=key,
            metadata={'payment_id': str(payment.id), 'booking_id': str(payment.booking_id), 'reason': reason},
        )
        refund.stripe_refund_id = result.get('id', '')

        # Proportional transfer reversal if the owner has already been paid.
        if payment.payout_reference and payment.transfer_amount:
            # The owner's share of *this* refund, in the transfer currency. (Scaling
            # transfer_amount instead under-reverses after earlier partial refunds,
            # because transfer_amount already excludes them.)
            available = _q(payment.transfer_amount - payment.transfer_reversed_amount)
            owner_part = payment.host_payout_amount * refund_amount / payment.amount
            reversal = min(available, _q(_to_transfer_currency(payment, owner_part)))
            if reversal > 0:
                rev = adapter.reverse_transfer(payment.payout_reference, reversal, idempotency_key=f'{key}-reversal')
                refund.reversal_amount = reversal
                refund.reversal_id = rev.get('id', '')
                payment.transfer_reversed_amount = _q(payment.transfer_reversed_amount + reversal)

        refund.status = Refund.Status.SUCCEEDED
        refund.save()
        payment.refunded_amount = _q(payment.refunded_amount + refund_amount)
        payment.status = Payment.Status.REFUNDED if payment.refunded_amount >= payment.amount else Payment.Status.SUCCEEDED
        if payment.refunded_amount >= payment.amount and payment.payout_status != Payment.PayoutStatus.PAID:
            payment.payout_status = Payment.PayoutStatus.NOT_DUE
        payment.save()
        Booking.objects.filter(pk=payment.booking_id).update(
            refund_amount=payment.refunded_amount, updated_at=timezone.now()
        )
    if reason == Refund.Reason.ADMIN:
        _notify(payment.customer, 'refund_issued', booking_id=payment.booking_id, amount=str(refund_amount),
                currency=payment.currency)
    return payment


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
def payout_amounts(payment: Payment) -> tuple[Decimal, Decimal, str]:
    """(owner share in charge currency, transfer amount, transfer currency).

    Owner share shrinks with refunds. The transfer uses the settlement currency of
    the charge (e.g. a CAD charge settled in USD is transferred in USD at the
    charge's own exchange rate)."""
    if not payment.amount:
        return Decimal('0'), Decimal('0'), payment.currency
    kept_ratio = (payment.amount - payment.refunded_amount) / payment.amount
    share = _q(payment.host_payout_amount * kept_ratio)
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
        & ~Q(dispute_status=Payment.DisputeStatus.OPEN)
        & (Q(booking__status=Booking.Status.COMPLETED) | Q(booking__status=Booking.Status.CANCELLED))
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
                share, amount, currency = payout_amounts(payment)
                if amount <= 0:
                    Payment.objects.filter(pk=payment.pk).update(payout_status=Payment.PayoutStatus.NOT_DUE,
                                                                 updated_at=timezone.now())
                    return Payment.objects.get(pk=payment.pk)
                settings_obj = getattr(payment.organization, 'payment_settings', None)
                if not settings_obj or not settings_obj.stripe_account_id or not settings_obj.stripe_payouts_enabled:
                    raise PaymentError("Owner's payout account is not enabled.")
                adapter = _get_gateway_adapter(payment.gateway)
                result = adapter.transfer_to_host(
                    organization=payment.organization,
                    amount=amount,
                    currency=currency,
                    idempotency_key=f'payout-{payment.id}',
                    source_transaction=payment.charge_id or None,
                    transfer_group=f'booking-{payment.booking_id}',
                    metadata={'payment_id': str(payment.id), 'booking_id': str(payment.booking_id)},
                )
            except Exception as exc:  # noqa: BLE001 - persist failure; the sweep retries with the same key
                failure = exc
            else:
                Payment.objects.filter(pk=payment.pk).update(
                    payout_status=Payment.PayoutStatus.PAID,
                    payout_reference=result.get('id', ''),
                    transfer_amount=amount,
                    transfer_currency=currency,
                    payout_last_error='',
                    updated_at=timezone.now(),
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
        Payment.objects.filter(pk=payment.pk).update(
            payout_status=Payment.PayoutStatus.FAILED, payout_last_error=str(failure)[:2000], updated_at=timezone.now()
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
    if not booking.deposit_amount or booking.deposit_amount <= 0:
        return
    Deposit.objects.get_or_create(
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


def authorize_deposit(deposit: Deposit) -> Deposit:
    """Place (or re-place) the hold. Declines are recorded and both parties are told."""
    booking = deposit.booking
    payment = deposit.payment
    if booking is None or payment is None:
        return deposit
    customer_id = booking.user.stripe_customer_id
    if not (customer_id and payment.payment_method_id):
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = 'No saved card for the deposit hold.'
        deposit.save(update_fields=['status', 'last_error', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    adapter = _get_gateway_adapter(payment.gateway)
    old_intent = deposit.payment_intent_id
    deposit.attempts += 1
    try:
        intent = adapter.place_hold(
            amount=deposit.amount, currency=deposit.currency, customer_id=customer_id,
            payment_method_id=payment.payment_method_id,
            idempotency_key=f'deposit-{deposit.id}-hold-{deposit.attempts}',
            metadata={'kind': 'deposit', 'deposit_id': str(deposit.id), 'booking_id': str(booking.id)},
        )
    except Exception as exc:  # noqa: BLE001 - card declined / authentication required
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = str(exc)[:2000]
        deposit.save(update_fields=['status', 'last_error', 'attempts', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    if intent.get('status') != 'requires_capture':
        deposit.status = Deposit.Status.FAILED
        deposit.last_error = f"Unexpected hold status: {intent.get('status')}"
        deposit.payment_intent_id = intent.get('id') or deposit.payment_intent_id
        deposit.save(update_fields=['status', 'last_error', 'payment_intent_id', 'attempts', 'updated_at'])
        _deposit_declined(deposit)
        return deposit
    deposit.status = Deposit.Status.AUTHORIZED
    deposit.payment_intent_id = intent['id']
    deposit.authorized_at = timezone.now()
    deposit.last_error = ''
    deposit.save()
    if old_intent and old_intent != intent['id']:
        try:
            adapter.cancel_intent(old_intent, idempotency_key=f'deposit-{deposit.id}-release-{old_intent}')
        except Exception:  # noqa: BLE001 - old hold may already have expired
            logger.info('Old deposit hold %s could not be cancelled (likely expired).', old_intent)
    return deposit


def _deposit_declined(deposit: Deposit) -> None:
    booking = deposit.booking
    _notify(booking.user, 'deposit_declined', booking_id=booking.id, amount=str(deposit.amount),
            currency=deposit.currency)
    org = booking.vehicle.organization
    if org and org.owner_id:
        _notify(org.owner, 'owner_deposit_declined', booking_id=booking.id)


def release_deposit(deposit: Deposit) -> Deposit:
    if deposit.status == Deposit.Status.AUTHORIZED and deposit.payment_intent_id:
        adapter = _get_gateway_adapter(deposit.payment.gateway if deposit.payment else Payment.Gateway.STRIPE)
        adapter.cancel_intent(deposit.payment_intent_id, idempotency_key=f'deposit-{deposit.id}-release')
        deposit.status = Deposit.Status.RELEASED
        deposit.is_released = True
    elif deposit.status in (Deposit.Status.SCHEDULED, Deposit.Status.FAILED):
        deposit.status = Deposit.Status.CANCELED
    deposit.save()
    return deposit


def release_deposit_for_booking(booking: Booking) -> None:
    deposit = Deposit.objects.filter(booking=booking).first()
    if deposit and deposit.status in (Deposit.Status.SCHEDULED, Deposit.Status.AUTHORIZED, Deposit.Status.FAILED):
        release_deposit(deposit)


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


def process_stripe_event(event: dict) -> tuple[str, Payment | None]:
    """Handle one verified Stripe event. Runs inside the webhook transaction."""
    from .connect import apply_stripe_account_update

    event_type = event.get('type') or ''
    obj = (event.get('data') or {}).get('object') or {}

    if event_type == 'account.updated':
        apply_stripe_account_update(account=obj)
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

    if event_type in ('refund.updated', 'refund.failed', 'charge.refund.updated'):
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
        if event_type == 'payment_intent.succeeded':
            payment = mark_payment_succeeded(payment=payment, transaction_id=intent_id)
        elif event_type == 'payment_intent.payment_failed':
            payment = mark_payment_failed(payment=payment, transaction_id=intent_id)
        elif event_type == 'payment_intent.canceled':
            Payment.objects.filter(pk=payment.pk, status=Payment.Status.PENDING).update(
                status=Payment.Status.CANCELED, updated_at=timezone.now()
            )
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


def _handle_refund_update(obj: dict):
    refund = Refund.objects.filter(stripe_refund_id=obj.get('id') or '').select_related('payment').first()
    if refund is None:
        return 'not_found', None
    if (obj.get('status') or '') in ('failed', 'canceled') and refund.status != Refund.Status.FAILED:
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=refund.payment_id)
            refund.status = Refund.Status.FAILED
            refund.last_error = obj.get('failure_reason') or obj.get('status') or ''
            refund.save(update_fields=['status', 'last_error'])
            payment.refunded_amount = max(Decimal('0'), _q(payment.refunded_amount - refund.amount))
            payment.status = Payment.Status.SUCCEEDED
            payment.save(update_fields=['refunded_amount', 'status', 'updated_at'])
            Booking.objects.filter(pk=payment.booking_id).update(refund_amount=payment.refunded_amount)
        alert_admins('Refund failed', f'Refund {refund.id} on payment {payment.id}: {refund.last_error}',
                     refund_id=refund.id)
        return 'processed', payment
    return 'processed', refund.payment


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
