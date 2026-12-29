"""
Phase 1 regression tests: money and booking safety. Each numbered test maps to
an item in the build brief. Stripe is replaced by vrcrides.testing.FakeStripe.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from bookings.models import Booking, BookingEvent
from bookings.policy import refund_percent
from bookings.services import cancel_booking, create_booking, mark_completed, transition
from bookings.tasks import expire_bookings
from payments.models import Deposit, Payment, PaymentWebhookEvent, Refund
from payments.services import (
    create_booking_payment,
    mark_payment_succeeded,
    payout_amounts,
    refund_payment,
)
from payments.tasks import manage_deposits, process_host_payout, release_due_payouts
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car

D = Decimal


class MoneyBase(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.org, self.car = owner_with_car(daily_rate='200.00')
        self.renter = make_user()
        self.admin = make_user(admin=True)

    def book(self, start_days=10, nights=2, car=None, user=None):
        start = days_from_now(start_days)
        return create_booking(user=user or self.renter, vehicle=car or self.car, start_at=start,
                              end_at=start + timedelta(days=nights))

    def hold(self, booking):
        """The renter's card is held (authorized), as Stripe reports it after the card step."""
        from payments.services import mark_payment_authorized

        payment = create_booking_payment(booking=booking, customer=booking.user)
        self.stripe.set_status(payment.transaction_id, 'requires_capture')
        return mark_payment_authorized(payment=payment, transaction_id=payment.transaction_id)

    def pay(self, booking):
        payment = create_booking_payment(booking=booking, customer=booking.user)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        return mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)

    def finish_trip(self, booking):
        booking.refresh_from_db()
        Booking.objects.filter(pk=booking.pk).update(
            start_at=timezone.now() - timedelta(days=3), end_at=timezone.now() - timedelta(hours=1)
        )
        # Both sides recorded pickup and return (trips.tests_stage1 covers those records themselves).
        from bookings.services import mark_completed, transition

        booking.refresh_from_db()
        if booking.status == Booking.Status.CONFIRMED:
            transition(booking.id, Booking.Status.IN_PROGRESS, actor_role='system', reason='pickup recorded')
        booking.refresh_from_db()
        if booking.status == Booking.Status.IN_PROGRESS:
            mark_completed(booking)
        booking.refresh_from_db()
        return booking

    def make_payout_due(self, payment):
        Payment.objects.filter(pk=payment.pk).update(payout_due_at=timezone.now() - timedelta(minutes=1))


class Item01RenterCannotSelfRefund(MoneyBase):
    def test_renter_refund_endpoint_is_forbidden_and_admin_can_refund(self):
        booking = self.book()
        payment = self.pay(booking)
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('payment-refund', args=[payment.id]), {}, format='json')
        self.assertEqual(res.status_code, 403)
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, 0)

        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('payment-refund', args=[payment.id]), {}, format='json')
        self.assertEqual(res.status_code, 403)

        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('payment-refund', args=[payment.id]), {'amount': '50.00'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('50.00'))


class Item02RefundAfterPayoutReversesTransfer(MoneyBase):
    def test_refund_after_payout_reverses_proportionally(self):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        self.assertEqual(process_host_payout(payment.id), 'paid')
        payment.refresh_from_db()
        self.assertEqual(payment.transfer_amount, D('340.00'))  # 400 - 15%

        refund_payment(payment=payment, amount=D('100.00'), actor=self.admin)
        payment.refresh_from_db()
        reversals = [kw for n, kw in self.stripe.calls if n == 'reverse_transfer']
        self.assertEqual(len(reversals), 1)
        self.assertEqual(reversals[0]['amount'], D('85.00'))  # 340 * 100/400
        self.assertEqual(payment.transfer_reversed_amount, D('85.00'))
        self.assertEqual(Refund.objects.get(payment=payment).reversal_amount, D('85.00'))


class Item03LatePaymentNeverReconfirms(MoneyBase):
    def test_payment_after_cancellation_is_refunded_and_does_not_confirm(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        # Renter cancels while Stripe is mid-flight; cancel at Stripe fails because it succeeded.
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.CANCELLED)
        other = self.book(user=make_user())  # someone else now holds the same dates
        self.stripe.set_status(payment.transaction_id, 'succeeded')

        mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.assertEqual(payment.refunded_amount, payment.amount)
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.NOT_DUE)
        self.assertEqual(Booking.objects.filter(vehicle=self.car, status=Booking.Status.CONFIRMED).count(), 0)
        other.refresh_from_db()
        self.assertEqual(other.status, Booking.Status.AWAITING_PAYMENT)

    def test_cancel_race_refunds_payment_that_succeeded_meanwhile(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        self.stripe.cancel_raises_status = 'succeeded'
        cancel_booking(booking, user=self.renter)
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(payment.status, Payment.Status.REFUNDED)


class Item04WebhookRetryAfterFailure(MoneyBase):
    def _event(self, payment, event_id='evt_1', type_='payment_intent.succeeded'):
        return {'id': event_id, 'type': type_, 'data': {'object': {'id': payment.transaction_id, 'metadata': {}}}}

    def _post(self, event):
        with patch('payments.views._verify_stripe_event', return_value=event):
            return self.client.post(reverse('stripe_webhook'), data=b'{}', content_type='application/json',
                                    HTTP_STRIPE_SIGNATURE='t=1,v1=x')

    def test_failed_processing_is_retried_not_ignored(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        event = self._event(payment)
        with patch('payments.views.process_stripe_event', side_effect=RuntimeError('db blip')):
            res = self._post(event)
        self.assertEqual(res.status_code, 500)
        stored = PaymentWebhookEvent.objects.get(event_id='evt_1')
        self.assertFalse(stored.processed)
        self.assertEqual(stored.attempts, 1)

        res = self._post(event)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['detail'], 'processed')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

        res = self._post(event)
        self.assertEqual(res.data['detail'], 'duplicate_ignored')

    def test_processed_event_is_skipped_under_redelivery(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        self._post(self._event(payment, 'evt_dup'))
        with patch('payments.views.process_stripe_event') as process:
            res = self._post(self._event(payment, 'evt_dup'))
        process.assert_not_called()
        self.assertEqual(res.data['detail'], 'duplicate_ignored')


class Item05PayoutRetryIsIdempotent(MoneyBase):
    def test_payout_uses_stable_key_and_second_worker_skips(self):
        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        self.stripe.fail_transfer = True
        self.assertEqual(process_host_payout(payment.id), 'failed')
        payment.refresh_from_db()
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.FAILED)

        self.stripe.fail_transfer = False
        self.assertEqual(process_host_payout(payment.id), 'paid')
        self.assertEqual(process_host_payout(payment.id), 'skipped')
        keys = self.stripe.keys('transfer_to_host')
        self.assertEqual(keys, [f'payout-{payment.id}', f'payout-{payment.id}'])

    def test_claim_is_exclusive(self):
        from payments.services import claim_payout

        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        self.assertTrue(claim_payout(payment.id))
        self.assertFalse(claim_payout(payment.id))  # concurrent worker gets nothing

    def test_refund_and_reversal_keys_are_stable(self):
        booking = self.book()
        payment = self.pay(booking)
        refund_payment(payment=payment, amount=D('10'), idempotency_key='refund-x')
        refund_payment(payment=payment, amount=D('10'), idempotency_key='refund-x')  # retry: no second refund
        self.assertEqual(self.stripe.count('refund_payment'), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('10.00'))


class Item06AbandonedCheckoutExpires(MoneyBase):
    def test_pending_payment_is_cancelled_then_dates_released(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        stats = expire_bookings()
        self.assertEqual(stats['unpaid_expired'], 1)
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)
        self.assertEqual(self.stripe.keys('cancel_intent'), [f'cancel-payment-{payment.id}'])
        # Dates are free again.
        self.book(user=make_user())

    def test_payment_that_succeeded_first_confirms_instead_of_expiring(self):
        booking = self.book()
        create_booking_payment(booking=booking, customer=self.renter)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.stripe.cancel_raises_status = 'succeeded'
        stats = expire_bookings()
        self.assertEqual(stats['confirmed_by_race'], 1)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_unanswered_request_expires_after_24h(self):
        # Card hold (2026-12-28): the card is held first, then the owner has 24 hours.
        self.car.instant_book = False
        self.car.save()
        booking = self.book()
        payment = self.hold(booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.HELD)
        self.assertAlmostEqual((booking.expires_at - timezone.now()).total_seconds(), 24 * 3600, delta=60)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        expire_bookings()
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)  # hold released, nothing charged
        self.assertEqual(self.stripe.count('capture_intent'), 0)


class Item07CheckoutReloadResumesIntent(MoneyBase):
    def test_reload_returns_existing_client_secret(self):
        booking = self.book()
        self.client.force_authenticate(self.renter)
        url = reverse('payment-list')
        first = self.client.post(url, {'booking_id': booking.id}, format='json', HTTP_IDEMPOTENCY_KEY='k1')
        self.assertEqual(first.status_code, 201, first.data)
        self.assertTrue(first.data['provider_data']['client_secret'])
        again = self.client.post(url, {'booking_id': booking.id}, format='json', HTTP_IDEMPOTENCY_KEY='k1')
        self.assertEqual(again.data['provider_data']['client_secret'], first.data['provider_data']['client_secret'])
        # New session without the key: same intent, not a 400.
        fresh = self.client.post(url, {'booking_id': booking.id}, format='json')
        self.assertEqual(fresh.status_code, 201, fresh.data)
        self.assertEqual(fresh.data['id'], first.data['id'])
        self.assertEqual(fresh.data['provider_data']['client_secret'], first.data['provider_data']['client_secret'])
        self.assertEqual(Payment.objects.filter(booking=booking).count(), 1)
        self.assertEqual(self.stripe.count('charge_customer'), 1)


class Item08CannotPayDeadBooking(MoneyBase):
    def test_cancelled_and_expired_bookings_cannot_be_paid(self):
        self.client.force_authenticate(self.renter)
        for status_ in (Booking.Status.CANCELLED, Booking.Status.EXPIRED, Booking.Status.DECLINED):
            booking = self.book(start_days=20 + len(status_))
            Booking.objects.filter(pk=booking.pk).update(status=status_)
            res = self.client.post(reverse('payment-list'), {'booking_id': booking.id}, format='json')
            self.assertEqual(res.status_code, 400, status_)
            self.assertIn('can no longer be paid', str(res.data))

    def test_window_closed_cannot_be_paid(self):
        booking = self.book()
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(seconds=5))
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('payment-list'), {'booking_id': booking.id}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_request_is_not_charged_before_owner_accepts(self):
        # Card hold: the card may be held before the owner answers, but never charged.
        self.car.instant_book = False
        self.car.save()
        booking = self.book()
        payment = self.hold(booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.HELD)
        self.assertEqual(payment.status, Payment.Status.AUTHORIZED)
        self.assertEqual(self.stripe.count('capture_intent'), 0)
        expire_bookings()  # the sweep does not charge it either
        self.assertEqual(self.stripe.count('capture_intent'), 0)


class Item09OnlyPaymentConfirms(MoneyBase):
    def test_owner_cannot_confirm_unpaid_booking(self):
        booking = self.book()
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-confirm', args=[booking.id]))
        self.assertEqual(res.status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.AWAITING_PAYMENT)

    def test_payment_confirms_and_is_audited(self):
        booking = self.book()
        self.pay(booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        events = list(BookingEvent.objects.filter(booking=booking).values_list('from_status', 'to_status'))
        self.assertEqual(events, [('', 'awaiting_payment'), ('awaiting_payment', 'confirmed')])


class Item10NoPastBookings(MoneyBase):
    def test_past_booking_rejected(self):
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('booking-list'), {
            'vehicle': self.car.id,
            'start_at': (timezone.now() - timedelta(days=2)).isoformat(),
            'end_at': (timezone.now() - timedelta(days=1)).isoformat(),
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('future', str(res.data))


class Item11PayoutTimingAndDeposit(MoneyBase):
    def test_no_payout_at_booking_and_deposit_excluded(self):
        self.car.security_deposit = D('500.00')
        self.car.save()
        booking = self.book()
        self.assertEqual(booking.total_amount, D('400.00'))  # deposit not in the charge
        self.assertEqual(booking.deposit_amount, D('500.00'))
        payment = self.pay(booking)
        self.assertEqual(self.stripe.count('transfer_to_host'), 0)
        self.assertIsNone(payment.payout_due_at)
        self.assertEqual(payment.amount, D('400.00'))
        self.assertEqual(payment.host_payout_amount, D('340.00'))
        self.assertEqual(payment.commission_amount, D('60.00'))
        self.assertEqual(release_due_payouts(), 0)

        self.finish_trip(booking)
        payment.refresh_from_db()
        self.assertIsNotNone(payment.payout_due_at)
        self.assertGreater(payment.payout_due_at, timezone.now() + timedelta(hours=23))
        self.assertEqual(release_due_payouts(), 0)  # not yet 24h
        self.make_payout_due(payment)
        self.assertEqual(release_due_payouts(), 1)
        transfer = [kw for n, kw in self.stripe.calls if n == 'transfer_to_host'][0]
        self.assertEqual(transfer['amount'], D('340.00'))
        self.assertEqual(transfer['source_transaction'], f'ch_{payment.transaction_id}')


class Item12CurrencyEverywhere(MoneyBase):
    stripe_kwargs = {'settle_currency': 'USD', 'exchange_rate': '0.73'}

    def test_canadian_car_prices_in_cad_and_transfer_uses_settlement(self):
        owner, org, car = owner_with_car(country='CA', daily_rate='150.00')
        self.assertEqual(car.currency, 'CAD')
        self.assertEqual(car.timezone, 'America/Toronto')
        start = days_from_now(9)
        res = self.client.get(reverse('booking-quote'), {
            'vehicle': car.id, 'start_date': start.date().isoformat(),
            'end_date': (start + timedelta(days=2)).date().isoformat(),
        })
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['currency'], 'CAD')
        self.assertNotIn('owner_payout', res.data)
        booking = self.book(car=car)
        self.assertEqual(booking.currency, 'CAD')
        payment = self.pay(booking)
        self.assertEqual(payment.currency, 'CAD')
        self.assertEqual(payment.settlement_currency, 'USD')
        self.assertEqual(payment.exchange_rate, D('0.73'))
        share, transfer, currency = payout_amounts(payment)
        self.assertEqual(share, D('255.00'))  # 300 - 15%
        self.assertEqual((transfer, currency), (D('186.15'), 'USD'))
        self.finish_trip(booking)
        self.make_payout_due(payment)
        process_host_payout(payment.id)
        payment.refresh_from_db()
        self.assertEqual((payment.transfer_amount, payment.transfer_currency), (D('186.15'), 'USD'))

        self.client.force_authenticate(self.renter)
        data = self.client.get(reverse('payment-detail', args=[payment.id])).data
        self.assertEqual(data['currency'], 'CAD')
        self.assertNotIn('host_payout_amount', data)  # owner-only field hidden from renter


class StatusMachineTests(MoneyBase):
    def test_exclusion_constraint_blocks_overlap_at_database_level(self):
        booking = self.book()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Booking.objects.create(
                user=make_user(), vehicle=self.car, start_at=booking.start_at + timedelta(hours=1),
                end_at=booking.end_at + timedelta(days=1), total_amount=1, status=Booking.Status.CONFIRMED,
            )
        # Non-holding statuses may overlap.
        Booking.objects.create(
            user=make_user(), vehicle=self.car, start_at=booking.start_at, end_at=booking.end_at, total_amount=1,
            status=Booking.Status.CANCELLED,
        )

    def test_invalid_transition_rejected(self):
        from bookings.services import BookingError

        booking = self.book()
        with self.assertRaises(BookingError):
            transition(booking.id, Booking.Status.COMPLETED)

    def test_trip_never_ends_by_itself_after_the_return_time(self):
        """The return is recorded by both sides; the old job no longer completes trips on its own."""
        from bookings.services import transition
        from bookings.tasks import advance_trips

        booking = self.book()
        self.pay(booking)
        transition(booking.id, Booking.Status.IN_PROGRESS, actor_role='system', reason='pickup recorded')
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(days=3),
                                                     end_at=timezone.now() - timedelta(hours=3))
        advance_trips()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)
        booking = self.finish_trip(booking)
        self.assertIsNotNone(booking.completed_at)

    def test_cannot_book_own_car(self):
        from bookings.services import BookingError

        with self.assertRaises(BookingError):
            self.book(user=self.owner)


class CancellationPolicyTests(MoneyBase):
    def test_policy_table(self):
        start = timezone.now() + timedelta(days=30)
        cases = [
            ('flexible', timedelta(hours=25), 'renter', 100), ('flexible', timedelta(hours=23), 'renter', 50),
            ('strict', timedelta(days=8), 'renter', 100), ('strict', timedelta(days=3), 'renter', 50),
            ('strict', timedelta(hours=47), 'renter', 0), ('flexible', -timedelta(hours=1), 'renter', 0),
            ('strict', timedelta(hours=1), 'owner', 100), ('flexible', -timedelta(hours=1), 'admin', 100),
        ]
        for policy, before, who, expected in cases:
            pct, _ = refund_percent(policy=policy, start_at=start, cancelled_by=who, now=start - before)
            self.assertEqual(pct, D(expected), (policy, before, who))

    def test_late_flexible_cancel_refunds_half_and_owner_keeps_share(self):
        booking = self.book(start_days=1, nights=2)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=10),
                                                     end_at=timezone.now() + timedelta(days=2))
        booking.refresh_from_db()
        payment = self.pay(booking)
        self.client.force_authenticate(self.renter)
        preview = self.client.get(reverse('booking-cancel-preview', args=[booking.id])).data
        self.assertEqual(preview['refund_percent'], '50')
        self.assertEqual(preview['refund_amount'], '200.00')
        res = self.client.post(reverse('booking-cancel', args=[booking.id]), {'reason': 'plans changed'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('200.00'))
        self.assertEqual(payout_amounts(payment)[0], D('170.00'))
        self.assertIsNotNone(payment.payout_due_at)

    def test_owner_cancel_always_full_refund(self):
        booking = self.book(start_days=1)
        payment = self.pay(booking)
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-cancel', args=[booking.id]), {}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.NOT_DUE)


class DisputeAndFailureWebhookTests(MoneyBase):
    def _post(self, event):
        with patch('payments.views._verify_stripe_event', return_value=event):
            return self.client.post(reverse('stripe_webhook'), data=b'{}', content_type='application/json')

    def test_dispute_pauses_payout_and_alerts_admin(self):
        from notifications.models import NotificationTask

        booking = self.book()
        payment = self.pay(booking)
        self.finish_trip(booking)
        self.make_payout_due(payment)
        res = self._post({'id': 'evt_d1', 'type': 'charge.dispute.created', 'data': {'object': {
            'id': 'dp_1', 'charge': payment.charge_id, 'amount': 40000, 'currency': 'usd', 'reason': 'fraudulent',
            'status': 'needs_response'}}})
        self.assertEqual(res.status_code, 200)
        payment.refresh_from_db()
        self.assertTrue(payment.payout_hold)
        self.assertEqual(payment.dispute_status, 'open')
        self.assertEqual(release_due_payouts(), 0)
        self.assertTrue(NotificationTask.objects.filter(user=self.admin, payload__event='admin_alert').exists())

        self._post({'id': 'evt_d2', 'type': 'charge.dispute.closed', 'data': {'object': {
            'id': 'dp_1', 'charge': payment.charge_id, 'amount': 40000, 'currency': 'usd', 'status': 'won'}}})
        payment.refresh_from_db()
        self.assertFalse(payment.payout_hold)
        self.assertEqual(release_due_payouts(), 1)

    def test_failed_refund_is_reverted_and_alerted(self):
        booking = self.book()
        payment = self.pay(booking)
        refund_payment(payment=payment, amount=D('50'), idempotency_key='rk')
        refund = Refund.objects.get(idempotency_key='rk')
        self.stripe.refunds['rk']['status'] = 'failed'  # what Stripe reports now (the webhook re-reads it)
        self._post({'id': 'evt_r', 'type': 'refund.failed', 'data': {'object': {
            'id': refund.stripe_refund_id, 'status': 'failed', 'failure_reason': 'expired_or_canceled_card'}}})
        payment.refresh_from_db()
        refund.refresh_from_db()
        self.assertEqual(refund.status, Refund.Status.FAILED)
        self.assertEqual(payment.refunded_amount, D('0.00'))

    def test_connected_payout_failure_recorded(self):
        res = self._post({'id': 'evt_p', 'type': 'payout.failed', 'account': self.org.payment_settings.stripe_account_id,
                          'data': {'object': {'id': 'po_1', 'failure_code': 'account_closed'}}})
        self.assertEqual(res.status_code, 200)
        self.org.payment_settings.refresh_from_db()
        self.assertIn('account_closed', self.org.payment_settings.last_payout_failure)


class DepositHoldTests(MoneyBase):
    def test_hold_placed_before_pickup_and_released_after_return(self):
        self.car.security_deposit = D('300')
        self.car.save()
        booking = self.book(start_days=1, nights=2)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=5),
                                                     end_at=timezone.now() + timedelta(days=2))
        booking.refresh_from_db()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        self.pay(booking)
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual(deposit.status, Deposit.Status.SCHEDULED)
        manage_deposits()
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, Deposit.Status.AUTHORIZED)
        self.assertEqual(self.stripe.count('charge_customer'), 1)  # hold is a separate intent, not the charge

        self.finish_trip(booking)
        Deposit.objects.filter(pk=deposit.pk).update(release_after=timezone.now() - timedelta(minutes=1))
        manage_deposits()
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, Deposit.Status.RELEASED)

    def test_declined_hold_notifies(self):
        from notifications.models import NotificationTask

        self.car.security_deposit = D('300')
        self.car.save()
        booking = self.book(start_days=1, nights=2)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=5),
                                                     end_at=timezone.now() + timedelta(days=2))
        booking.refresh_from_db()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        self.pay(booking)
        self.stripe.fail_hold = True
        manage_deposits()
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual(deposit.status, Deposit.Status.FAILED)
        self.assertTrue(NotificationTask.objects.filter(user=self.owner, payload__event='owner_deposit_declined').exists())

    def test_long_trip_hold_is_reauthorized(self):
        self.car.security_deposit = D('300')
        self.car.save()
        booking = self.book(start_days=1, nights=10)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(days=7),
                                                     end_at=timezone.now() + timedelta(days=3),
                                                     status=Booking.Status.AWAITING_PAYMENT)
        booking.refresh_from_db()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        self.pay(booking)
        manage_deposits()
        deposit = Deposit.objects.get(booking=booking)
        first_intent = deposit.payment_intent_id
        Deposit.objects.filter(pk=deposit.pk).update(authorized_at=timezone.now() - timedelta(days=6, hours=1))
        manage_deposits()
        deposit.refresh_from_db()
        self.assertEqual(deposit.status, Deposit.Status.AUTHORIZED)
        self.assertNotEqual(deposit.payment_intent_id, first_intent)
        self.assertIn(first_intent, [kw['intent_id'] for n, kw in self.stripe.calls if n == 'cancel_intent'])


class RequestToBookTests(MoneyBase):
    def test_card_held_then_owner_accepts_and_it_is_charged(self):
        self.car.instant_book = False
        self.car.save()
        booking = self.book()
        self.assertLessEqual((booking.expires_at - timezone.now()).total_seconds(), 20 * 60 + 5)  # card step
        self.hold(booking)
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-accept', args=[booking.id]))
        self.assertEqual(res.status_code, 200, res.data)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.stripe.count('capture_intent'), 1)
        self.assertEqual(Payment.objects.get(booking=booking).status, Payment.Status.SUCCEEDED)

    def test_other_member_cannot_accept(self):
        self.car.instant_book = False
        self.car.save()
        booking = self.book()
        self.client.force_authenticate(make_user())
        res = self.client.post(reverse('booking-accept', args=[booking.id]))
        self.assertIn(res.status_code, (403, 404))


class CompletedPayoutForStatusTests(TestCase):
    def test_mark_completed_requires_valid_state(self):
        from bookings.services import BookingError

        owner, org, car = owner_with_car()
        renter = make_user()
        start = days_from_now(5)
        booking = create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=1))
        with self.assertRaises(BookingError):
            mark_completed(booking)
