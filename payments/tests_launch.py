"""
Launch hardening (each test failed on the code before its fix).

2. Automatic refunds (late payment, cancellation) that fail at Stripe are recorded,
   retried on a schedule with the same idempotency key, and admins are alerted after
   repeated failures.
3. A payout retry after a partial refund never sends a second transfer: an existing
   transfer is found, recorded, and the difference reversed.
4. Payouts held for the Stripe settlement are re-checked on a schedule; other holds
   are left alone.
5. Listing and payout need the Stripe `transfers` capability to be active.
6. After a lost dispute, an admin can reverse the owner's transfer (audited); it is
   never automatic.
7. A failed deposit re-authorization alerts the admin and the owner.
"""

from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from adminops.models import AuditLog
from assets.listing import listing_issues, publicly_listed
from bookings.models import Booking
from bookings.services import cancel_booking
from notifications.models import NotificationTask
from payments.models import Deposit, Dispute, OrganizationPaymentSettings, Payment, Refund
from payments.services import (
    SETTLEMENT_HOLD_REASON,
    PaymentError,
    create_booking_payment,
    mark_payment_succeeded,
    process_stripe_event,
    refund_payment,
)
from payments import tasks
from payments.tasks import manage_deposits, process_host_payout

from .tests_money import MoneyBase


class FailedAutomaticRefundTests(MoneyBase):
    def _make_due(self, refund):
        Refund.objects.filter(pk=refund.pk).update(next_retry_at=timezone.now() - timedelta(minutes=1))

    def test_late_payment_refund_failure_is_recorded_then_retried_with_same_key(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.EXPIRED)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        self.stripe.fail_refund = True

        mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)  # must not raise

        refund = Refund.objects.get(payment=payment)
        self.assertEqual((refund.reason, refund.status, refund.attempts), (Refund.Reason.LATE_PAYMENT,
                                                                           Refund.Status.FAILED, 1))
        self.assertIsNotNone(refund.next_retry_at)
        self.stripe.fail_refund = False
        self._make_due(refund)
        tasks.retry_failed_refunds()
        refund.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.SUCCEEDED)
        self.assertEqual(payment.refunded_amount, payment.amount)
        keys = self.stripe.keys('refund_payment')
        self.assertEqual(len(keys), 2)
        self.assertEqual(len(set(keys)), 1)  # same idempotency key on retry

    def test_cancellation_still_cancels_when_refund_fails_and_is_retried(self):
        booking = self.book(start_days=20)
        payment = self.pay(booking)
        self.stripe.fail_refund = True

        cancelled = cancel_booking(booking, user=self.renter, reason='plans changed')

        self.assertEqual(cancelled.status, Booking.Status.CANCELLED)
        refund = Refund.objects.get(payment=payment)
        self.assertEqual((refund.reason, refund.status), (Refund.Reason.CANCELLATION, Refund.Status.FAILED))
        self.stripe.fail_refund = False
        self._make_due(refund)
        tasks.retry_failed_refunds()
        booking.refresh_from_db()
        self.assertEqual(booking.refund_amount, payment.amount)  # flexible, 20 days out: 100%

    def test_admins_alerted_after_repeated_failures_and_when_retries_stop(self):
        booking = self.book(start_days=20)
        payment = self.pay(booking)
        self.stripe.fail_refund = True
        cancel_booking(booking, user=self.renter)
        refund = Refund.objects.get(payment=payment)
        with patch('payments.services.alert_admins') as alert:
            for _ in range(2):
                self._make_due(refund)
                tasks.retry_failed_refunds()
            refund.refresh_from_db()
            self.assertEqual(refund.attempts, 3)
            self.assertEqual(alert.call_count, 1)
            # Stripe keeps an idempotency key for 24h: after that, stop and hand over to an admin.
            Refund.objects.filter(pk=refund.pk).update(created_at=timezone.now() - timedelta(hours=24))
            self._make_due(refund)
            tasks.retry_failed_refunds()
            refund.refresh_from_db()
            self.assertIsNone(refund.next_retry_at)
            self.assertEqual(alert.call_count, 2)
        self.assertEqual(len(set(self.stripe.keys('refund_payment'))), 1)

    def test_admin_refund_failure_still_raises(self):
        """Stripe answered with an error: nothing was refunded, so nothing is recorded.
        (No answer at all is different: see tests_stripe_real, it is recorded and retried.)"""
        from vrcrides.testing import stripe_error

        booking = self.book()
        payment = self.pay(booking)
        self.stripe.refund_error = stripe_error('Charge already refunded')
        with self.assertRaises(Exception):
            refund_payment(payment=payment, amount=D('10'), reason=Refund.Reason.ADMIN, actor=self.admin)
        self.assertFalse(Refund.objects.filter(payment=payment).exists())


class PayoutRetryAfterPartialRefundTests(MoneyBase):
    def _paid_trip(self):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        return booking, payment

    def test_retry_with_new_amount_sends_exactly_one_transfer(self):
        booking, payment = self._paid_trip()
        self.stripe.fail_transfer = True  # fails before Stripe creates anything
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.stripe.fail_transfer = False
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.ADMIN, actor=self.admin)

        self.assertEqual(process_host_payout(payment.id), 'paid')

        payment.refresh_from_db()
        self.assertEqual(len(self.stripe.transfers), 1)
        self.assertEqual(payment.transfer_amount, D('255.00'))  # (400 - 100) * 85%
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.PAID)

    def test_transfer_created_but_response_lost_is_recorded_and_difference_reversed(self):
        booking, payment = self._paid_trip()
        self.stripe.transfer_lost_response = True  # Stripe creates it, we never hear back
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.stripe.transfer_lost_response = False
        self.assertEqual(len(self.stripe.transfers), 1)
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.ADMIN, actor=self.admin)

        self.assertEqual(process_host_payout(payment.id), 'paid')

        payment.refresh_from_db()
        self.assertEqual(len(self.stripe.transfers), 1)  # never a second transfer
        existing = next(iter(self.stripe.transfers.values()))
        self.assertEqual(payment.payout_reference, existing['id'])
        self.assertEqual(payment.transfer_amount, D('340.00'))  # what was actually sent
        self.assertEqual(payment.transfer_reversed_amount, D('85.00'))  # 340 - 255
        reversals = [c for c in self.stripe.calls if c[0] == 'reverse_transfer']
        self.assertEqual([(c[1]['transfer_id'], c[1]['amount']) for c in reversals], [(existing['id'], D('85.00'))])


    def _lost_transfer(self):
        booking, payment = self._paid_trip()
        self.stripe.transfer_lost_response = True  # Stripe creates it, we never hear back
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.stripe.transfer_lost_response = False
        return booking, payment, next(iter(self.stripe.transfers.values()))

    def test_full_refund_after_lost_transfer_response_reverses_that_transfer(self):
        """Review finding: the full refund set NOT_DUE and the payout never ran again,
        so the owner kept the whole transfer of a fully refunded booking."""
        _, payment, existing = self._lost_transfer()

        refund_payment(payment=payment, reason=Refund.Reason.ADMIN, actor=self.admin)

        payment.refresh_from_db()
        self.assertEqual(len(self.stripe.transfers), 1)
        self.assertEqual(payment.payout_reference, existing['id'])
        self.assertEqual(payment.transfer_reversed_amount, D('340.00'))  # all of it back
        reversals = [c[1] for c in self.stripe.calls if c[0] == 'reverse_transfer']
        self.assertEqual(sum(r['amount'] for r in reversals), D('340.00'))

    def test_payout_with_nothing_left_still_adopts_and_reverses_an_earlier_transfer(self):
        _, payment, existing = self._lost_transfer()
        # Fully refunded by a path that never touched the transfer (e.g. recorded from a webhook).
        Payment.objects.filter(pk=payment.pk).update(refunded_amount=payment.amount)

        process_host_payout(payment.id)

        payment.refresh_from_db()
        self.assertEqual(len(self.stripe.transfers), 1)
        self.assertEqual(payment.payout_reference, existing['id'])
        self.assertEqual(payment.transfer_reversed_amount, D('340.00'))


class RefundRetryInteractionTests(MoneyBase):
    def test_payout_waits_while_a_refund_is_retrying_so_owner_is_not_shorted_twice(self):
        """Review finding: the payout excluded a retrying refund, then the successful
        retry reversed the owner's share of it again."""
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        self.stripe.fail_refund = True
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.assertEqual(refund.status, Refund.Status.FAILED)

        process_host_payout(payment.id)
        self.assertEqual(len(self.stripe.transfers), 0)  # waits for the refund

        self.stripe.fail_refund = False
        Refund.objects.filter(pk=refund.pk).update(next_retry_at=timezone.now() - timedelta(minutes=1))
        tasks.retry_failed_refunds()
        self.assertEqual(process_host_payout(payment.id), 'paid')

        payment.refresh_from_db()
        self.assertEqual(payment.transfer_amount - payment.transfer_reversed_amount, D('255.00'))  # (400-100)*85%

    def test_no_retry_after_the_idempotency_window(self):
        """Review finding: a late retry (workers down) could resend after Stripe dropped
        the key, refunding twice if the first call had gone through."""
        booking = self.book(start_days=20)
        payment = self.pay(booking)
        self.stripe.fail_refund = True
        refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION)
        refund = Refund.objects.get(payment=payment)
        self.stripe.fail_refund = False
        Refund.objects.filter(pk=refund.pk).update(created_at=timezone.now() - timedelta(hours=23, minutes=30),
                                                   next_retry_at=timezone.now() - timedelta(minutes=1))

        with patch('payments.services.alert_admins') as alert:
            tasks.retry_failed_refunds()
            # Re-entering with the same key must not resend either.
            refund_payment(payment=payment, amount=D('100'), reason=Refund.Reason.CANCELLATION,
                           idempotency_key=refund.idempotency_key)

        refund.refresh_from_db()
        self.assertEqual(self.stripe.count('refund_payment'), 1)
        self.assertEqual(refund.status, Refund.Status.FAILED)
        self.assertIsNone(refund.next_retry_at)
        self.assertEqual(alert.call_count, 1)
        self.assertIn('Stripe dashboard', alert.call_args[0][1])

class SettlementHoldRecheckTests(MoneyBase):
    stripe_kwargs = {'settle_currency': 'USD', 'exchange_rate': '0.73'}

    def test_only_settlement_holds_are_rechecked_and_released(self):
        from vrcrides.testing import owner_with_car

        _, _, car = owner_with_car(country='CA', daily_rate='150.00')
        self.stripe.settlement_pending = True
        payments = {}
        for i, reason in enumerate([SETTLEMENT_HOLD_REASON, 'Payment disputed', 'Damage claim open', 'Admin hold']):
            booking = self.book(car=car, start_days=10 + 3 * i)
            payment = self.pay(booking)
            Payment.objects.filter(pk=payment.pk).update(payout_hold=True, payout_hold_reason=reason)
            payments[reason] = payment
        self.stripe.settlement_pending = False

        tasks.recheck_settlement_holds()

        settled = Payment.objects.get(pk=payments[SETTLEMENT_HOLD_REASON].pk)
        self.assertFalse(settled.payout_hold)
        self.assertEqual(settled.settlement_currency, 'USD')
        for reason in ('Payment disputed', 'Damage claim open', 'Admin hold'):
            other = Payment.objects.get(pk=payments[reason].pk)
            self.assertTrue(other.payout_hold)
            self.assertEqual(other.payout_hold_reason, reason)
            self.assertEqual(other.settlement_currency, '')  # not touched


class TransfersCapabilityTests(MoneyBase):
    def test_listing_and_payout_need_active_transfers_capability(self):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        other = self.book(start_days=30)
        OrganizationPaymentSettings.objects.filter(organization=self.org).update(stripe_transfers_active=False)

        from assets.models import Vehicle

        self.assertTrue(listing_issues(Vehicle.objects.get(pk=self.car.pk)))
        self.assertFalse(publicly_listed().filter(pk=self.car.pk).exists())
        self.assertEqual(process_host_payout(payment.id), 'failed')
        self.assertEqual(self.stripe.count('transfer_to_host'), 0)
        with self.assertRaises(PaymentError):
            create_booking_payment(booking=other, customer=self.renter)

        account_id = OrganizationPaymentSettings.objects.get(organization=self.org).stripe_account_id
        self.stripe.accounts[account_id] = {'transfers': 'active', 'payouts': 'active', 'requirements_status': 'none', 'requirements_due': [], 'requirements_errors': False}  # Stripe now says transfers are active
        process_stripe_event({'id': 'evt_acct', 'type': 'account.updated', 'data': {'object': {'id': account_id}}})
        self.assertEqual(listing_issues(Vehicle.objects.get(pk=self.car.pk)), [])
        self.assertTrue(publicly_listed().filter(pk=self.car.pk).exists())

    def test_inactive_capability_from_stripe_turns_readiness_off(self):
        account_id = OrganizationPaymentSettings.objects.get(organization=self.org).stripe_account_id
        self.stripe.accounts[account_id] = {**{'transfers': 'active', 'payouts': 'active', 'requirements_status': 'none', 'requirements_due': [], 'requirements_errors': False}, 'transfers': 'restricted'}
        process_stripe_event({'id': 'evt_acct2', 'type': 'account.updated', 'data': {'object': {'id': account_id}}})
        self.assertFalse(OrganizationPaymentSettings.objects.get(organization=self.org).payouts_ready)


class LostDisputeReversalTests(MoneyBase):
    def _lost_dispute_after_payout(self):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        self.assertEqual(process_host_payout(payment.id), 'paid')
        payment.refresh_from_db()
        charge = {'id': 'dp_1', 'charge': payment.charge_id, 'payment_intent': payment.transaction_id,
                  'amount': 40000, 'currency': 'usd', 'reason': 'fraudulent', 'status': 'needs_response'}
        process_stripe_event({'id': 'evt_d1', 'type': 'charge.dispute.created', 'data': {'object': charge}})
        process_stripe_event({'id': 'evt_d2', 'type': 'charge.dispute.closed',
                              'data': {'object': {**charge, 'status': 'lost'}}})
        return payment, Dispute.objects.get(stripe_dispute_id='dp_1')

    def test_admin_reverses_owner_transfer_once_with_audit(self):
        payment, dispute = self._lost_dispute_after_payout()
        self.assertEqual(self.stripe.count('reverse_transfer'), 0)  # never automatic

        url = reverse('dispute-reverse-owner-transfer', args=[dispute.id])
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(url, {'note': 'x'}).status_code, 403)
        self.client.force_authenticate(self.admin)
        body = self.client.get(reverse('dispute-list')).json()
        listed = (body['results'] if isinstance(body, dict) else body)[0]
        self.assertTrue(listed['owner_payout_sent'])  # lets the admin page offer the action
        self.assertIsNone(listed['owner_reversed_at'])
        res = self.client.post(url, {'note': 'Lost chargeback, owner informed'})
        self.assertEqual(res.status_code, 200, res.data)

        payment.refresh_from_db()
        self.assertEqual(payment.transfer_reversed_amount, payment.transfer_amount)
        calls = [c[1] for c in self.stripe.calls if c[0] == 'reverse_transfer']
        self.assertEqual([(c['amount'], c['idempotency_key']) for c in calls],
                         [(payment.transfer_amount, f'dispute-{dispute.id}-owner-reversal')])
        log = AuditLog.objects.get(action='dispute: owner transfer reversed')
        self.assertEqual(log.actor, self.admin)
        self.assertEqual(log.metadata['dispute_id'], dispute.id)
        self.assertEqual(self.client.post(url).status_code, 400)  # nothing left to reverse
        self.assertEqual(self.stripe.count('reverse_transfer'), 1)

    def test_only_for_lost_disputes(self):
        booking = self.book()
        payment = self.pay(booking)
        process_stripe_event({'id': 'evt_d3', 'type': 'charge.dispute.created', 'data': {'object': {
            'id': 'dp_2', 'charge': payment.charge_id, 'amount': 100, 'currency': 'usd', 'status': 'needs_response'}}})
        dispute = Dispute.objects.get(stripe_dispute_id='dp_2')
        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('dispute-reverse-owner-transfer', args=[dispute.id]))
        self.assertEqual(res.status_code, 400)


class DepositReauthFailureTests(MoneyBase):
    def test_failed_reauthorization_keeps_the_earlier_hold_alerts_admin_and_asks_the_renter(self):
        self.car.security_deposit = D('300')
        self.car.save()
        booking = self.book(start_days=1, nights=10)
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        self.pay(booking)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.IN_PROGRESS,
                                                     start_at=timezone.now() - timedelta(days=7))
        deposit = Deposit.objects.get(booking=booking)
        Deposit.objects.filter(pk=deposit.pk).update(
            status=Deposit.Status.AUTHORIZED, payment_intent_id='pi_old', attempts=1,
            authorized_at=timezone.now() - timedelta(days=7))
        self.stripe.fail_hold = True

        with patch('payments.services.alert_admins') as alert:
            manage_deposits()

        deposit.refresh_from_db()
        # Review, Dec 2026: the earlier hold is still on the card, so it is kept (not marked failed).
        self.assertEqual((deposit.status, deposit.payment_intent_id), (Deposit.Status.AUTHORIZED, 'pi_old'))
        alert.assert_called_once()
        self.assertTrue(NotificationTask.objects.filter(user=self.renter, payload__event='deposit_declined').exists())
        # The car is already out: "do not hand over the car" would be wrong.
        self.assertFalse(NotificationTask.objects.filter(user=self.owner,
                                                         payload__event='owner_deposit_declined').exists())

    def test_one_broken_deposit_does_not_stop_the_sweep(self):
        self.car.security_deposit = D('300')
        self.car.save()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        first = self.book(start_days=1, nights=2)
        second = self.book(start_days=5, nights=2)
        for booking in (first, second):
            self.pay(booking)
        Deposit.objects.update(authorize_after=timezone.now() - timedelta(minutes=1))
        real = __import__('payments.services', fromlist=['authorize_deposit']).authorize_deposit
        broken = Deposit.objects.get(booking=first).id

        def flaky(deposit):
            if deposit.id == broken:
                raise RuntimeError('unexpected')
            return real(deposit)

        with patch('payments.services.authorize_deposit', side_effect=flaky), \
                patch('payments.services.alert_admins') as alert:
            manage_deposits()
        self.assertEqual(Deposit.objects.get(booking=second).status, Deposit.Status.AUTHORIZED)
        alert.assert_called_once()


class StripeTestRunGuardTests(SimpleTestCase):
    """The Stripe test-mode script must never run against live mode or print a key."""

    def test_refuses_anything_but_a_test_secret_key(self):
        from io import StringIO
        from unittest.mock import patch

        from django.core.management import CommandError, call_command

        for key in ('', 'sk_live_abc123', 'rk_live_abc123', 'pk_test_abc123', 'rk_test_abc123'):
            out, err = StringIO(), StringIO()
            with patch.dict('os.environ', {'STRIPE_SECRET_KEY': key}), \
                    patch('stripe.Account.create') as create, self.assertRaises(CommandError) as ctx:
                call_command('stripe_test_run', stdout=out, stderr=err)
            self.assertIn('sk_test_', str(ctx.exception))
            create.assert_not_called()
            if key:
                self.assertNotIn(key, str(ctx.exception) + out.getvalue() + err.getvalue())
