"""
QA only: "Test payment, no real money".

Stands in for StripeGateway while the QA site has no Stripe test keys (payments.services.test_payments_active:
QA_TOOLS on, ENVIRONMENT staging/development, no STRIPE_SECRET_KEY). Nothing leaves the server and no money moves.
The renter's page shows two buttons instead of a card form (POST /api/payments/<id>/test_pay/), which move the
stored intent the way Stripe would (requires_capture after a successful card hold). QA_TOOLS is refused at
start-up on the live site (vrcrides/environment.py).
"""

import hashlib
import uuid
from decimal import Decimal

from .base import PaymentGateway

TEST_PUBLISHABLE_KEY = 'test_mode'


def _key_id(prefix: str, key: str | None) -> str:
    return f"{prefix}_test_{hashlib.sha256((key or uuid.uuid4().hex).encode()).hexdigest()[:20]}"


class TestPaymentsGateway(PaymentGateway):
    __test__ = False  # not a unittest class

    def _intent(self, intent_id: str):
        from payments.models import TestPaymentIntent

        return TestPaymentIntent.objects.filter(pk=intent_id).first()

    def _dict(self, intent) -> dict:
        return {'id': intent.id, 'status': intent.status, 'client_secret': f'{intent.id}_secret_test',
                'publishable_key': TEST_PUBLISHABLE_KEY, 'test_mode': True, 'latest_charge': f'ch_{intent.id}',
                'payment_method': 'pm_test_card', 'amount': int(intent.amount * 100), 'currency': intent.currency.lower()}

    # ---- rental charge ---------------------------------------------------
    def ensure_customer(self, *, user) -> str:
        return f'cus_test_{user.id.hex[:12]}' if hasattr(user.id, 'hex') else f'cus_test_{user.id}'

    def charge_customer(self, amount: Decimal, currency: str, metadata: dict, *, idempotency_key: str | None = None,
                        customer_id: str | None = None, capture_method: str = 'automatic') -> dict:
        from payments.models import TestPaymentIntent

        intent, _ = TestPaymentIntent.objects.get_or_create(
            id=_key_id('pi', idempotency_key),
            defaults={'amount': Decimal(amount), 'currency': currency.upper(), 'capture_method': capture_method,
                      'metadata': dict(metadata or {})},
        )
        return self._dict(intent)

    def retrieve_intent(self, intent_id: str) -> dict:
        intent = self._intent(intent_id)
        if intent is None:
            return {'id': intent_id, 'status': 'canceled', 'test_mode': True}
        return self._dict(intent)

    def cancel_intent(self, intent_id: str, *, idempotency_key: str) -> dict:
        intent = self._intent(intent_id)
        if intent is None:
            return {'id': intent_id, 'status': 'canceled'}
        if intent.status == 'succeeded':
            raise RuntimeError('This PaymentIntent cannot be canceled because it has a status of succeeded.')
        intent.status = 'canceled'
        intent.save(update_fields=['status', 'updated_at'])
        return self._dict(intent)

    def capture_intent(self, intent_id: str, *, idempotency_key: str) -> dict:
        intent = self._intent(intent_id)
        if intent is None:
            raise RuntimeError('No such test payment.')
        if intent.status == 'succeeded':
            return self._dict(intent)
        if intent.status != 'requires_capture':
            raise RuntimeError(f'This PaymentIntent could not be captured because it has a status of {intent.status}.')
        intent.status = 'succeeded'
        intent.captured_amount = intent.amount
        intent.save(update_fields=['status', 'captured_amount', 'updated_at'])
        return self._dict(intent)

    def get_charge_settlement(self, intent_id: str) -> dict:
        intent = self._intent(intent_id)
        amount = intent.amount if intent else None
        return {'charge_id': f'ch_{intent_id}', 'payment_method_id': 'pm_test_card',
                'settlement_currency': intent.currency if intent else '', 'settlement_amount': amount,
                'exchange_rate': None}

    def fetch_status(self, payment_id: str) -> dict:
        return {'id': payment_id, 'status': self.retrieve_intent(payment_id).get('status')}

    # ---- refunds ---------------------------------------------------------
    def refund_payment(self, payment_id: str, amount: Decimal | None = None, *, idempotency_key: str | None = None,
                       metadata: dict | None = None) -> dict:
        intent = self._intent(payment_id)
        refund_id = _key_id('re', idempotency_key)
        if intent is not None:
            refunds = intent.metadata.setdefault('_refunds', [])
            if not any(r['id'] == refund_id for r in refunds):
                value = Decimal(amount) if amount is not None else intent.amount - intent.refunded_amount
                refunds.append({'id': refund_id, 'amount': str(value), 'metadata': dict(metadata or {})})
                intent.refunded_amount += value
                intent.save(update_fields=['metadata', 'refunded_amount', 'updated_at'])
        return {'id': refund_id, 'status': 'succeeded'}

    def list_refunds(self, *, payment_intent: str) -> list[dict]:
        intent = self._intent(payment_intent)
        if intent is None:
            return []
        return [{'id': r['id'], 'amount': Decimal(r['amount']), 'currency': intent.currency, 'status': 'succeeded',
                 'payment_intent': payment_intent, 'metadata': r.get('metadata') or {}}
                for r in intent.metadata.get('_refunds', [])]

    def retrieve_refund(self, refund_id: str) -> dict:
        from payments.models import TestPaymentIntent

        for intent in TestPaymentIntent.objects.filter(metadata___refunds__contains=[{'id': refund_id}]):
            for refund in self.list_refunds(payment_intent=intent.id):
                if refund['id'] == refund_id:
                    return refund
        raise RuntimeError(f'No such refund: {refund_id}')

    # ---- owner payouts (no money moves) ----------------------------------
    def transfer_to_host(self, organization, amount: Decimal, currency: str, *, idempotency_key: str | None = None,
                         source_transaction: str | None = None, transfer_group: str | None = None,
                         metadata: dict | None = None) -> dict:
        return {'id': _key_id('tr', idempotency_key), 'status': 'succeeded'}

    def list_transfers(self, *, transfer_group: str) -> list[dict]:
        return []

    def reverse_transfer(self, transfer_id: str, amount: Decimal, *, idempotency_key: str,
                         metadata: dict | None = None) -> dict:
        return {'id': _key_id('trr', idempotency_key)}

    def list_transfer_reversals(self, transfer_id: str) -> list[dict]:
        return []

    # ---- security deposit holds ------------------------------------------
    def place_hold(self, *, amount: Decimal, currency: str, customer_id: str, payment_method_id: str,
                   idempotency_key: str, metadata: dict) -> dict:
        from payments.models import TestPaymentIntent

        if payment_method_id == 'pm_test_decline':
            # QA: the "Decline (test)" card refuses holds the way a real card can.
            raise RuntimeError('Your card was declined.')
        intent, _ = TestPaymentIntent.objects.get_or_create(
            id=_key_id('pi_hold', idempotency_key),
            defaults={'amount': Decimal(amount), 'currency': currency.upper(), 'capture_method': 'manual',
                      'status': 'requires_capture', 'metadata': dict(metadata or {})},
        )
        return self._dict(intent)

    def capture_hold(self, intent_id: str, *, amount: Decimal, idempotency_key: str) -> dict:
        intent = self._intent(intent_id)
        if intent is not None and intent.status == 'requires_capture':
            intent.status = 'succeeded'
            intent.captured_amount = Decimal(amount)
            intent.save(update_fields=['status', 'captured_amount', 'updated_at'])
        return self.retrieve_intent(intent_id)
