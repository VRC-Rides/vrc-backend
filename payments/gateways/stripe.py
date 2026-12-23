"""
Stripe adapter: separate charges and transfers with Connect Express accounts (US + CA).

* The platform charges the renter (PaymentIntent on the platform account).
* After the trip, the owner's share is sent with a Transfer linked to the charge
  via `source_transaction`. The transfer currency and amount come from the
  charge's settled balance transaction, because a CAD charge can settle in USD.
* Refunds never touch an existing transfer, so refunds after payout also create a
  proportional TransferReversal.
* Every POST carries a stable idempotency key chosen by the caller, so retries
  (Celery, webhooks, double clicks) can never move money twice.
"""

import os
from decimal import Decimal, ROUND_HALF_UP

from .base import PaymentGateway

CENTS = Decimal('0.01')
USABLE_INTENT_STATUSES = {'requires_payment_method', 'requires_confirmation', 'requires_action', 'processing'}


def to_minor(amount: Decimal) -> int:
    return int((Decimal(amount).quantize(CENTS, rounding=ROUND_HALF_UP) * 100).to_integral_value())


def from_minor(value: int | None) -> Decimal:
    return (Decimal(value or 0) / Decimal(100)).quantize(CENTS)


def _get(obj, key, default=None):
    if obj is None:
        return default
    try:
        return obj[key]
    except (KeyError, TypeError, AttributeError):
        return getattr(obj, key, default)


class StripeGateway(PaymentGateway):
    def __init__(self) -> None:
        import stripe

        self._stripe = stripe
        self._stripe.api_key = os.getenv('STRIPE_SECRET_KEY', '')

    # ---- customers -------------------------------------------------------
    def ensure_customer(self, *, user) -> str:
        if user.stripe_customer_id:
            return user.stripe_customer_id
        customer = self._stripe.Customer.create(
            email=user.email,
            metadata={'user_id': str(user.id)},
            idempotency_key=f'customer-{user.id}',
        )
        return customer['id']

    # ---- rental charge ---------------------------------------------------
    def charge_customer(self, amount: Decimal, currency: str, metadata: dict, *, idempotency_key: str | None = None,
                        customer_id: str | None = None) -> dict:
        params = {
            'amount': to_minor(amount),
            'currency': currency.lower(),
            'metadata': metadata,
            'automatic_payment_methods': {'enabled': True},
        }
        if customer_id:
            params['customer'] = customer_id
            # Save the card so the separate deposit hold can be placed before pickup.
            params['setup_future_usage'] = 'off_session'
        intent = self._stripe.PaymentIntent.create(**params, idempotency_key=idempotency_key)
        return self._intent_dict(intent)

    def retrieve_intent(self, intent_id: str) -> dict:
        return self._intent_dict(self._stripe.PaymentIntent.retrieve(intent_id))

    def cancel_intent(self, intent_id: str, *, idempotency_key: str) -> dict:
        intent = self._stripe.PaymentIntent.cancel(intent_id, idempotency_key=idempotency_key)
        return self._intent_dict(intent)

    def _intent_dict(self, intent) -> dict:
        return {
            'id': _get(intent, 'id'),
            'status': _get(intent, 'status'),
            'client_secret': _get(intent, 'client_secret'),
            'publishable_key': os.getenv('STRIPE_PUBLISHABLE_KEY', ''),
            'latest_charge': _get(intent, 'latest_charge'),
            'payment_method': _get(intent, 'payment_method'),
            'amount': _get(intent, 'amount'),
            'currency': _get(intent, 'currency'),
        }

    def get_charge_settlement(self, intent_id: str) -> dict:
        """Charge id + what actually landed on the platform balance (currency, amount, rate)."""
        intent = self._stripe.PaymentIntent.retrieve(
            intent_id, expand=['latest_charge.balance_transaction']
        )
        charge = _get(intent, 'latest_charge')
        bt = _get(charge, 'balance_transaction') if charge else None
        payment_method = _get(intent, 'payment_method')
        if isinstance(payment_method, dict) or (payment_method and not isinstance(payment_method, str)):
            payment_method = _get(payment_method, 'id')
        result = {
            'charge_id': _get(charge, 'id') if charge and not isinstance(charge, str) else (charge or ''),
            'payment_method_id': payment_method or '',
            'settlement_currency': '',
            'settlement_amount': None,
            'exchange_rate': None,
        }
        if bt and not isinstance(bt, str):
            result['settlement_currency'] = (_get(bt, 'currency') or '').upper()
            result['settlement_amount'] = from_minor(_get(bt, 'amount'))
            rate = _get(bt, 'exchange_rate')
            result['exchange_rate'] = Decimal(str(rate)) if rate else None
        return result

    # ---- payouts ---------------------------------------------------------
    def transfer_to_host(self, organization, amount: Decimal, currency: str, *, idempotency_key: str | None = None,
                         source_transaction: str | None = None, transfer_group: str | None = None,
                         metadata: dict | None = None) -> dict:
        params = {
            'amount': to_minor(amount),
            'currency': currency.lower(),
            'destination': organization.payment_settings.stripe_account_id,
            'metadata': {'organization_id': str(organization.id), **(metadata or {})},
        }
        if source_transaction:
            params['source_transaction'] = source_transaction
        if transfer_group:
            params['transfer_group'] = transfer_group
        transfer = self._stripe.Transfer.create(**params, idempotency_key=idempotency_key)
        return {'id': transfer['id'], 'status': 'succeeded'}

    def list_transfers(self, *, transfer_group: str) -> list[dict]:
        """Transfers already made for one booking (to find one whose response was lost)."""
        page = self._stripe.Transfer.list(transfer_group=transfer_group, limit=100)
        return [
            {
                'id': t['id'], 'amount': from_minor(t['amount']), 'currency': (t['currency'] or '').upper(),
                'amount_reversed': from_minor(_get(t, 'amount_reversed') or 0),
                'metadata': dict(_get(t, 'metadata') or {}), 'transfer_group': _get(t, 'transfer_group'),
            }
            for t in page.auto_paging_iter()
        ]

    def retrieve_account(self, account_id: str) -> dict:
        account = self._stripe.Account.retrieve(account_id)
        return {
            'id': account['id'], 'charges_enabled': _get(account, 'charges_enabled'),
            'payouts_enabled': _get(account, 'payouts_enabled'), 'details_submitted': _get(account, 'details_submitted'),
            'capabilities': dict(_get(account, 'capabilities') or {}),
        }

    def reverse_transfer(self, transfer_id: str, amount: Decimal, *, idempotency_key: str) -> dict:
        reversal = self._stripe.Transfer.create_reversal(
            transfer_id, amount=to_minor(amount), idempotency_key=idempotency_key
        )
        return {'id': reversal['id']}

    # ---- refunds ---------------------------------------------------------
    def refund_payment(self, payment_id: str, amount: Decimal | None = None, *, idempotency_key: str | None = None,
                       metadata: dict | None = None) -> dict:
        params = {'payment_intent': payment_id}
        if amount is not None:
            params['amount'] = to_minor(amount)
        if metadata:
            params['metadata'] = metadata
        refund = self._stripe.Refund.create(**params, idempotency_key=idempotency_key)
        return {'id': refund['id'], 'status': refund['status']}

    def fetch_status(self, payment_id: str) -> dict:
        intent = self._stripe.PaymentIntent.retrieve(payment_id)
        return {'id': intent['id'], 'status': intent['status']}

    # ---- deposit holds ---------------------------------------------------
    def place_hold(self, *, amount: Decimal, currency: str, customer_id: str, payment_method_id: str,
                   idempotency_key: str, metadata: dict) -> dict:
        intent = self._stripe.PaymentIntent.create(
            amount=to_minor(amount),
            currency=currency.lower(),
            customer=customer_id,
            payment_method=payment_method_id,
            capture_method='manual',
            off_session=True,
            confirm=True,
            metadata=metadata,
            idempotency_key=idempotency_key,
        )
        return self._intent_dict(intent)

    def capture_hold(self, intent_id: str, *, amount: Decimal, idempotency_key: str) -> dict:
        intent = self._stripe.PaymentIntent.capture(
            intent_id, amount_to_capture=to_minor(amount), idempotency_key=idempotency_key
        )
        return self._intent_dict(intent)

    # ---- Connect accounts ------------------------------------------------
    def create_connected_account(self, *, country: str, email: str | None, organization_id: int) -> dict:
        # Express dashboard, platform-controlled fees and losses (controller params replace
        # the deprecated `type`). Owners only receive transfers, and cross-border
        # US<->CA payouts require the full service agreement, so we request
        # `transfers` and keep the default (full) agreement.
        account = self._stripe.Account.create(
            country=country,
            email=email,
            controller={
                'stripe_dashboard': {'type': 'express'},
                'fees': {'payer': 'application'},
                'losses': {'payments': 'application'},
            },
            capabilities={'transfers': {'requested': True}},
            metadata={'organization_id': str(organization_id)},
            idempotency_key=f'connect-account-{organization_id}-{country}',
        )
        return {'id': account['id']}

    def create_account_link(self, *, account_id: str, refresh_url: str, return_url: str) -> dict:
        link = self._stripe.AccountLink.create(
            account=account_id, refresh_url=refresh_url, return_url=return_url, type='account_onboarding'
        )
        return {'url': link['url'], 'expires_at': _get(link, 'expires_at')}
