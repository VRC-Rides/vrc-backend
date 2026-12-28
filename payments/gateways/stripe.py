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


def _plain(obj):
    """A Stripe response as plain Python data. stripe-python 13+ objects are not dicts
    (.get() and dict() raise), so every response is converted here, once."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, 'to_dict'):
        return obj.to_dict()  # recursive
    return dict(obj)


def _get(obj, key, default=None):
    """Read a field from plain data (or a nested id string)."""
    if not isinstance(obj, dict):
        return default
    value = obj.get(key, default)
    return default if value is None else value


class StripeGateway(PaymentGateway):
    def __init__(self) -> None:
        import stripe

        self._stripe = stripe
        self._stripe.api_key = os.getenv('STRIPE_SECRET_KEY', '')

    # ---- customers -------------------------------------------------------
    def ensure_customer(self, *, user) -> str:
        if user.stripe_customer_id:
            return user.stripe_customer_id
        customer = _plain(self._stripe.Customer.create(
            email=user.email,
            metadata={'user_id': str(user.id)},
            idempotency_key=f'customer-{user.id}',
        ))
        return customer['id']

    # ---- rental charge ---------------------------------------------------
    def charge_customer(self, amount: Decimal, currency: str, metadata: dict, *, idempotency_key: str | None = None,
                        customer_id: str | None = None, capture_method: str = 'automatic') -> dict:
        params = {
            'amount': to_minor(amount),
            'currency': currency.lower(),
            'metadata': metadata,
            'automatic_payment_methods': {'enabled': True},
        }
        if capture_method == 'manual':
            # Card hold: the bank authorizes now; capture_intent charges once the booking is approved.
            params['capture_method'] = 'manual'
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

    def capture_intent(self, intent_id: str, *, idempotency_key: str) -> dict:
        """Charge a held card (the whole authorized amount)."""
        intent = self._stripe.PaymentIntent.capture(intent_id, idempotency_key=idempotency_key)
        return self._intent_dict(intent)

    def _intent_dict(self, intent) -> dict:
        intent = _plain(intent)
        latest_charge = intent.get('latest_charge')
        payment_method = intent.get('payment_method')
        return {
            'id': _get(intent, 'id'),
            'status': _get(intent, 'status'),
            'client_secret': _get(intent, 'client_secret'),
            'publishable_key': os.getenv('STRIPE_PUBLISHABLE_KEY', ''),
            'latest_charge': _get(latest_charge, 'id') if isinstance(latest_charge, dict) else latest_charge,
            'payment_method': _get(payment_method, 'id') if isinstance(payment_method, dict) else payment_method,
            'amount': _get(intent, 'amount'),
            'currency': _get(intent, 'currency'),
        }

    def get_charge_settlement(self, intent_id: str) -> dict:
        """Charge id + what actually landed on the platform balance (currency, amount, rate)."""
        intent = _plain(self._stripe.PaymentIntent.retrieve(
            intent_id, expand=['latest_charge.balance_transaction']
        ))
        charge = intent.get('latest_charge')
        bt = _get(charge, 'balance_transaction')
        payment_method = intent.get('payment_method')
        if isinstance(payment_method, dict):
            payment_method = payment_method.get('id')
        result = {
            'charge_id': _get(charge, 'id', '') if isinstance(charge, dict) else (charge or ''),
            'payment_method_id': payment_method or '',
            'settlement_currency': '',
            'settlement_amount': None,
            'exchange_rate': None,
        }
        if isinstance(bt, dict):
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
        transfer = _plain(self._stripe.Transfer.create(**params, idempotency_key=idempotency_key))
        return {'id': transfer['id'], 'status': 'succeeded'}

    def list_transfers(self, *, transfer_group: str) -> list[dict]:
        """Transfers already made for one booking (to find one whose response was lost)."""
        page = self._stripe.Transfer.list(transfer_group=transfer_group, limit=100)
        found = []
        for item in page.auto_paging_iter():
            t = _plain(item)
            found.append({
                'id': t['id'], 'amount': from_minor(t.get('amount')), 'currency': (t.get('currency') or '').upper(),
                'amount_reversed': from_minor(t.get('amount_reversed') or 0),
                'metadata': dict(t.get('metadata') or {}), 'transfer_group': t.get('transfer_group'),
            })
        return found

    def list_transfer_reversals(self, transfer_id: str) -> list[dict]:
        """Reversals already made on a transfer (checked before any new reversal key is used)."""
        page = self._stripe.Transfer.list_reversals(transfer_id, limit=100)
        found = []
        for item in page.auto_paging_iter():
            r = _plain(item)
            found.append({'id': r['id'], 'amount': from_minor(r.get('amount')), 'metadata': dict(r.get('metadata') or {})})
        return found

    # Owner accounts are Accounts v2: read readiness from the recipient configuration and the
    # requirements, never from v1 fields. Anything missing or unrecognised stays None (not ready).
    ACCOUNT_INCLUDE = ['configuration.recipient', 'requirements']

    def _v2(self):
        return self._stripe.StripeClient(os.getenv('STRIPE_SECRET_KEY', '')).v2.core

    @staticmethod
    def _readiness(account: dict) -> dict:
        balance = (((account.get('configuration') or {}).get('recipient') or {}).get('capabilities') or {}) \
            .get('stripe_balance') or {}

        def status(name):
            return (balance.get(name) or {}).get('status')

        requirements = account.get('requirements')
        due, errors, req_status = [], False, None
        if isinstance(requirements, dict):
            summary = (requirements.get('summary') or {}).get('minimum_deadline') or {}
            entries = requirements.get('entries') or []
            req_status = summary.get('status') or ('none' if not entries else None)
            for entry in entries:
                deadline = (entry.get('minimum_deadline') or {}).get('status')
                if entry.get('awaiting_action_from') == 'user' and deadline in ('currently_due', 'past_due'):
                    due.append(entry.get('description') or 'More information')
                    errors = errors or bool(entry.get('errors'))
        return {'id': account.get('id'), 'transfers': status('stripe_transfers'), 'payouts': status('payouts'),
                'requirements_status': req_status, 'requirements_due': due, 'requirements_errors': errors}

    def retrieve_account(self, account_id: str) -> dict:
        account = _plain(self._v2().accounts.retrieve(account_id, {'include': self.ACCOUNT_INCLUDE}))
        return self._readiness(account)

    def reverse_transfer(self, transfer_id: str, amount: Decimal, *, idempotency_key: str,
                         metadata: dict | None = None) -> dict:
        params = {'amount': to_minor(amount)}
        if metadata:
            params['metadata'] = metadata
        reversal = _plain(self._stripe.Transfer.create_reversal(transfer_id, **params, idempotency_key=idempotency_key))
        return {'id': reversal['id']}

    # ---- refunds ---------------------------------------------------------
    def refund_payment(self, payment_id: str, amount: Decimal | None = None, *, idempotency_key: str | None = None,
                       metadata: dict | None = None) -> dict:
        params = {'payment_intent': payment_id}
        if amount is not None:
            params['amount'] = to_minor(amount)
        if metadata:
            params['metadata'] = metadata
        refund = _plain(self._stripe.Refund.create(**params, idempotency_key=idempotency_key))
        return {'id': refund['id'], 'status': refund.get('status')}

    @staticmethod
    def _refund_dict(r: dict) -> dict:
        return {'id': r['id'], 'amount': from_minor(r.get('amount')), 'currency': (r.get('currency') or '').upper(),
                'status': r.get('status'), 'payment_intent': r.get('payment_intent'),
                'metadata': dict(r.get('metadata') or {})}

    def list_refunds(self, *, payment_intent: str) -> list[dict]:
        """Refunds already made on a payment (checked before any new refund key is used)."""
        page = self._stripe.Refund.list(payment_intent=payment_intent, limit=100)
        return [self._refund_dict(_plain(item)) for item in page.auto_paging_iter()]

    def retrieve_refund(self, refund_id: str) -> dict:
        return self._refund_dict(_plain(self._stripe.Refund.retrieve(refund_id)))

    def fetch_status(self, payment_id: str) -> dict:
        intent = _plain(self._stripe.PaymentIntent.retrieve(payment_id))
        return {'id': intent['id'], 'status': intent.get('status')}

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
    def create_connected_account(self, *, country: str, email: str, organization_id, idempotency_key: str,
                                 metadata: dict | None = None) -> dict:
        """POST /v2/core/accounts: Express dashboard, the platform collects fees and carries losses,
        and the owner only receives transfers (recipient stripe_balance.stripe_transfers).
        v2 replays a successful create for the same key (30 days) and does not replay errors."""
        account = _plain(self._v2().accounts.create({
            'contact_email': email,
            'identity': {'country': country},
            'dashboard': 'express',
            'defaults': {'responsibilities': {'fees_collector': 'application', 'losses_collector': 'application'}},
            'configuration': {'recipient': {'capabilities': {'stripe_balance': {'stripe_transfers': {'requested': True}}}}},
            'metadata': metadata or {'organization_id': str(organization_id)},
            'include': self.ACCOUNT_INCLUDE,
        }, {'idempotency_key': idempotency_key}))
        return {'id': account['id']}

    def create_account_link(self, *, account_id: str, refresh_url: str, return_url: str,
                            use_case: str = 'account_onboarding') -> dict:
        """POST /v2/core/account_links for the recipient configuration (onboarding, or account_update
        once the owner has submitted their details)."""
        link = _plain(self._v2().account_links.create({'account': account_id, 'use_case': {
            'type': use_case,
            use_case: {'configurations': ['recipient'], 'refresh_url': refresh_url, 'return_url': return_url},
        }}))
        return {'url': link['url'], 'expires_at': link.get('expires_at')}

    def close_account(self, account_id: str) -> None:
        self._v2().accounts.close(account_id, {'applied_configurations': ['recipient']})

    def retrieve_event_account_id(self, event_id: str) -> str | None:
        """Full v2 event (thin events carry no data), e.g. v2.core.account_link.returned."""
        event = _plain(self._v2().events.retrieve(event_id))
        return ((event.get('data') or {}).get('account_id')) or None
