"""fix/stripe-real: unresolved refunds, Stripe idempotency replays, dashboard refunds, partial disputes.

Order 400.00 USD rental, owner share 85% = 340.00 (MoneyBase: 2 nights at 200.00).
"""
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from adminops.models import AuditLog
from payments import tasks
from payments.models import Dispute, Payment, Refund
from payments.services import PaymentError, process_stripe_event, refund_payment, reverse_owner_transfer_for_dispute
from payments.tasks import process_host_payout
from vrcrides.testing import stripe_error

from .tests_money import MoneyBase


class Base(MoneyBase):
    def paid_trip(self, *, due=True):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        if due:
            self.make_payout_due(payment)
        return booking, payment

    def paid_out(self):
        booking, payment = self.paid_trip()
        self.assertEqual(process_host_payout(payment.id), 'paid')
        payment.refresh_from_db()
        return booking, payment

    def due_now(self, refund):
        Refund.objects.filter(pk=refund.pk).update(next_retry_at=timezone.now() - timedelta(minutes=1))

    def net_transfer(self, payment):
        payment.refresh_from_db()
        return payment.transfer_amount - payment.transfer_reversed_amount


# ---- 2. Unresolved automatic refunds block payout; admin resolves (audited) ----------------
class UnresolvedRefundTests(Base):
    def stopped_refund(self):
        booking, payment = self.paid_trip()
        self.stripe.fail_refund = True
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        Refund.objects.filter(pk=refund.pk).update(next_retry_at=None)  # automatic retries have stopped
        self.stripe.fail_refund = False
        return payment, refund

    def test_payout_blocked_after_retries_stop(self):
        payment, _ = self.stopped_refund()
        process_host_payout(payment.id)
        self.assertEqual(len(self.stripe.transfers), 0)

    def test_admin_resolves_by_retry_then_owner_is_paid_the_reduced_share(self):
        payment, refund = self.stopped_refund()
        url = reverse('refund-retry', args=[refund.id])
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(url, {'note': 'x'}).status_code, 403)
        self.client.force_authenticate(self.admin)
        res = self.client.post(url, {'note': 'Customer chased us'})
        self.assertEqual(res.status_code, 200, res.data)
        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        log = AuditLog.objects.get(action='refund: resolved by retry')
        self.assertEqual(log.metadata['refund_id'], refund.id)

        self.assertEqual(process_host_payout(payment.id), 'paid')
        self.assertEqual(self.net_transfer(payment), D('255.00'))

    def test_admin_links_a_refund_that_already_exists_in_stripe(self):
        payment, refund = self.stopped_refund()
        self.stripe.external_refunds.append({'id': 're_dash', 'amount': D('100.00'), 'currency': 'USD',
                                             'status': 'succeeded', 'payment_intent': payment.transaction_id,
                                             'metadata': {}})
        self.stripe.external_refunds.append({'id': 're_other', 'amount': D('100.00'), 'currency': 'USD',
                                             'status': 'succeeded', 'payment_intent': 'pi_someone_else',
                                             'metadata': {}})
        url = reverse('refund-link', args=[refund.id])
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(url, {'stripe_refund_id': 're_other'}).status_code, 400)
        calls_before = self.stripe.count('refund_payment')

        res = self.client.post(url, {'stripe_refund_id': 're_dash', 'note': 'Refunded by phone'})

        self.assertEqual(res.status_code, 200, res.data)
        refund.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual((refund.status, refund.stripe_refund_id), (Refund.Status.SUCCEEDED, 're_dash'))
        self.assertEqual(self.stripe.count('refund_payment'), calls_before)  # nothing new sent
        self.assertEqual(payment.refunded_amount, D('100.00'))
        self.assertTrue(AuditLog.objects.filter(action='refund: linked to Stripe refund').exists())
        # The same Stripe refund cannot be linked twice.
        self.assertEqual(self.client.post(url, {'stripe_refund_id': 're_dash'}).status_code, 400)


# ---- 3. Same key only when no response; definite error -> look up, then a new key ---------
class IdempotencyReplayTests(Base):
    def test_refund_after_definite_error_uses_a_new_key(self):
        booking, payment = self.paid_trip(due=False)
        self.stripe.refund_error = stripe_error('Charge is not yet available')
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.stripe.refund_error = None  # Stripe would still replay the saved error for the old key
        self.due_now(refund)

        tasks.retry_failed_refunds()

        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        keys = self.stripe.keys('refund_payment')
        self.assertEqual(len(set(keys)), 2)
        self.assertEqual(len(self.stripe.refunds), 1)  # refunded once

    def test_refund_created_despite_error_is_found_not_repeated(self):
        booking, payment = self.paid_trip(due=False)
        self.stripe.refund_error_after_create = stripe_error('Internal error', status=500)
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.stripe.refund_error_after_create = None
        self.due_now(refund)

        tasks.retry_failed_refunds()

        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        self.assertEqual(len(self.stripe.refunds), 1)
        self.assertEqual(self.stripe.count('refund_payment'), 1)  # found by lookup, not sent again

    def test_no_response_keeps_the_same_key(self):
        booking, payment = self.paid_trip(due=False)
        self.stripe.fail_refund = True  # network error: no answer
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.stripe.fail_refund = False
        self.due_now(refund)
        tasks.retry_failed_refunds()
        keys = self.stripe.keys('refund_payment')
        self.assertEqual((len(keys), len(set(keys))), (2, 1))

    def test_reversal_after_definite_error_uses_a_new_key_and_reverses_once(self):
        booking, payment = self.paid_out()
        self.stripe.reversal_error = stripe_error('Transfer reversal not allowed right now')
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.assertEqual(refund.status, Refund.Status.FAILED)
        self.stripe.reversal_error = None
        self.due_now(refund)

        tasks.retry_failed_refunds()

        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        self.assertEqual(len(self.stripe.refunds), 1)  # the Stripe refund from the first try was found
        self.assertEqual(len(self.stripe.reversals), 1)
        self.assertEqual(self.net_transfer(payment), D('255.00'))

    def test_payout_after_definite_error_uses_a_new_key_and_pays_once(self):
        booking, payment = self.paid_trip()
        self.stripe.transfer_error = stripe_error('Insufficient available balance')
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.stripe.transfer_error = None

        self.assertEqual(process_host_payout(payment.id), 'paid')

        self.assertEqual(len(self.stripe.transfers), 1)
        keys = self.stripe.keys('transfer_to_host')
        self.assertEqual(len(set(keys)), 2)

    def test_payout_created_despite_error_is_adopted(self):
        booking, payment = self.paid_trip()
        self.stripe.transfer_error_after_create = stripe_error('Internal error', status=500)
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.stripe.transfer_error_after_create = None

        self.assertEqual(process_host_payout(payment.id), 'paid')

        self.assertEqual(len(self.stripe.transfers), 1)
        self.assertEqual(self.net_transfer(payment), D('340.00'))

    def test_admin_refund_without_response_is_kept_and_retried_not_lost(self):
        booking, payment = self.paid_trip(due=False)
        self.stripe.fail_refund = True  # no answer: Stripe may have refunded
        with self.assertRaises(PaymentError):
            refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.ADMIN, actor=self.admin)
        refund = Refund.objects.get(payment=payment)  # recorded, so the payout waits and it is retried
        self.assertEqual(refund.status, Refund.Status.FAILED)
        self.assertIsNotNone(refund.next_retry_at)
        self.stripe.fail_refund = False
        self.due_now(refund)
        tasks.retry_failed_refunds()
        keys = self.stripe.keys('refund_payment')
        self.assertEqual(len(set(keys)), 1)  # same key: never a second refund


# ---- 4. Refunds made in the Stripe dashboard ------------------------------------------------
class DashboardRefundTests(Base):
    def event(self, payment, refund_id, amount_minor, *, event_type='refund.created', metadata=None,
              status='succeeded'):
        if not metadata and not any(r['id'] == refund_id for r in self.stripe.external_refunds):
            self.stripe.external_refunds.append({'id': refund_id, 'amount': D(amount_minor) / 100, 'currency': 'USD',
                                                 'status': status, 'payment_intent': payment.transaction_id,
                                                 'metadata': {}})
        return {'id': f'evt_{refund_id}_{event_type}', 'type': event_type, 'data': {'object': {
            'id': refund_id, 'object': 'refund', 'amount': amount_minor, 'currency': 'usd', 'status': status,
            'payment_intent': payment.transaction_id, 'metadata': metadata or {}}}}

    def test_dashboard_refund_after_payout_reverses_owner_share_once(self):
        booking, payment = self.paid_out()
        with patch('payments.services.alert_admins'):
            process_stripe_event(self.event(payment, 're_dash', 10000))
            process_stripe_event(self.event(payment, 're_dash', 10000))  # replayed
            process_stripe_event(self.event(payment, 're_dash', 10000, event_type='refund.updated'))
        payment.refresh_from_db()
        refund = Refund.objects.get(payment=payment)
        self.assertEqual((refund.reason, refund.amount, refund.stripe_refund_id),
                         (Refund.Reason.STRIPE_DASHBOARD, D('100.00'), 're_dash'))
        self.assertEqual(payment.refunded_amount, D('100.00'))
        self.assertEqual([r['amount'] for r in self.stripe.reversals], [D('85.00')])

    def test_our_own_refund_event_is_not_counted_twice(self):
        booking, payment = self.paid_out()
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.ADMIN, actor=self.admin)
        refund = Refund.objects.get(payment=payment)
        process_stripe_event(self.event(payment, refund.stripe_refund_id, 10000,
                                        metadata={'refund_id': str(refund.id)}))
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('100.00'))
        self.assertEqual(Refund.objects.filter(payment=payment).count(), 1)
        self.assertEqual(len(self.stripe.reversals), 1)

    def test_dashboard_refund_before_payout_reduces_the_payout(self):
        booking, payment = self.paid_trip()
        with patch('payments.services.alert_admins'):
            process_stripe_event(self.event(payment, 're_dash', 10000))
        self.assertEqual(process_host_payout(payment.id), 'paid')
        self.assertEqual(self.net_transfer(payment), D('255.00'))
        self.assertEqual(self.stripe.reversals, [])


# ---- 5. Lost dispute: only the owner's share of the disputed amount ------------------------
class PartialDisputeTests(Base):
    def test_partial_lost_dispute_reverses_only_owner_share_of_it(self):
        booking, payment = self.paid_out()
        with patch('payments.services.alert_admins'):
            process_stripe_event({'id': 'evt_dp', 'type': 'charge.dispute.closed', 'data': {'object': {
                'id': 'dp_part', 'object': 'dispute', 'charge': payment.charge_id,
                'payment_intent': payment.transaction_id, 'amount': 10000, 'currency': 'usd',
                'reason': 'product_not_received', 'status': 'lost'}}})
        dispute = Dispute.objects.get(stripe_dispute_id='dp_part')
        self.assertEqual(dispute.status, 'lost')

        reverse_owner_transfer_for_dispute(dispute, actor=self.admin, note='partial')

        dispute.refresh_from_db()
        self.assertEqual(dispute.owner_reversal_amount, D('85.00'))  # 85% of 100.00, not all 340.00
        self.assertEqual(self.net_transfer(payment), D('255.00'))


# ---- Review findings ----------------------------------------------------------------------
class ReviewFindingTests(Base):
    def dashboard_refund(self, payment, refund_id='re_hand', amount=D('100.00'), status='succeeded'):
        self.stripe.external_refunds.append({'id': refund_id, 'amount': amount, 'currency': 'USD', 'status': status,
                                             'payment_intent': payment.transaction_id, 'metadata': {}})
        return {'id': f'evt_{refund_id}', 'type': 'refund.created', 'data': {'object': {
            'id': refund_id, 'object': 'refund', 'amount': int(amount * 100), 'currency': 'usd',
            'status': 'succeeded', 'payment_intent': payment.transaction_id, 'metadata': {}}}}

    def test_stopped_refund_is_not_payout_eligible(self):
        from payments.services import payout_eligible_q

        booking, payment = self.paid_trip()
        self.stripe.fail_refund = True
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        Refund.objects.filter(payment=payment).update(next_retry_at=None)
        self.assertFalse(Payment.objects.filter(payout_eligible_q(), pk=payment.pk).exists())

    def test_failed_refund_covered_by_a_hand_refund_in_stripe_is_linked_not_refunded_again(self):
        """Admin refunds by hand in the dashboard; the webhook records it; linking the failed
        row to it must close the failed row without a second Stripe refund."""
        booking, payment = self.paid_trip()
        self.stripe.fail_refund = True
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        failed = Refund.objects.get(payment=payment)
        Refund.objects.filter(pk=failed.pk).update(next_retry_at=None)
        self.stripe.fail_refund = False
        with patch('payments.services.alert_admins'):
            process_stripe_event(self.dashboard_refund(payment))
        sent = self.stripe.count('refund_payment')

        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('refund-link', args=[failed.id]),
                               {'stripe_refund_id': 're_hand', 'note': 'Refunded by hand in Stripe'})

        self.assertEqual(res.status_code, 200, res.data)
        failed.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(failed.status, Refund.Status.REPLACED)
        self.assertEqual(payment.refunded_amount, D('100.00'))  # counted once
        self.assertEqual(self.stripe.count('refund_payment'), sent)
        self.assertEqual(process_host_payout(payment.id), 'paid')  # block lifted
        self.assertEqual(self.net_transfer(payment), D('255.00'))

    def test_webhook_acts_on_stripes_current_refund_status_not_the_event(self):
        booking, payment = self.paid_out()
        event = self.dashboard_refund(payment, status='failed')  # event is stale: Stripe now says failed
        with patch('payments.services.alert_admins'):
            process_stripe_event(event)
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('0.00'))
        self.assertFalse(Refund.objects.filter(payment=payment).exists())
        self.assertEqual(self.stripe.reversals, [])

    def test_admin_refund_made_at_stripe_is_kept_when_the_reversal_fails(self):
        booking, payment = self.paid_out()
        self.stripe.reversal_error = stripe_error('Reversal not allowed right now')
        with self.assertRaises(PaymentError):
            refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.ADMIN, actor=self.admin)
        refund = Refund.objects.get(payment=payment)  # not rolled back: the customer was refunded
        self.assertTrue(refund.stripe_refund_id)
        self.assertEqual(refund.status, Refund.Status.FAILED)
        self.stripe.reversal_error = None
        self.due_now(refund)
        tasks.retry_failed_refunds()
        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        self.assertEqual(len(self.stripe.refunds), 1)  # one refund at Stripe
        self.assertEqual(len(self.stripe.reversals), 1)
