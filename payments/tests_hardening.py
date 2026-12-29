"""
Pre-merge hardening (each test failed on the code before its fix):

1. Cancelling decides from the locked, current booking row: a payment that confirmed
   the booking meanwhile is refunded under the cancellation policy.
2. A declined card never strands checkout: the same idempotency key resumes the open
   PaymentIntent (or replaces a cancelled one), and there is never more than one
   payable intent per booking.
3. Settlement currency is never guessed: if Stripe has not settled the charge yet,
   it is filled in by charge.updated or re-fetched before payout; if it is still
   missing at payout time the payout is held and admins are alerted.
4. Renter insurance proof counts only once an admin verifies it; admins are alerted
   on upload, the renter sees "waiting for review", and the payment window does
   not run out during review.
"""

from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking
from bookings.policy import preview_refund
from bookings.services import cancel_booking
from bookings.tasks import expire_bookings
from insurance.models import BookingInsurance
from payments.models import Payment, Refund
from payments.services import (
    PaymentError,
    create_booking_payment,
    mark_payment_failed,
    process_stripe_event,
)
from payments.tasks import process_host_payout
from vrcrides.testing import days_from_now, owner_with_car, open_documents

from .tests_money import MoneyBase

from vrcrides.testing import REAL_PNG as PNG  # noqa: E402


class CancelDecidesFromCurrentRowTests(MoneyBase):
    def test_payment_confirming_meanwhile_is_refunded_under_policy(self):
        _, _, car = owner_with_car(daily_rate='200.00', policy='strict')
        start = days_from_now(4)  # strict: 50% back between 7 days and 48h before pickup
        from bookings.services import create_booking

        stale = create_booking(user=self.renter, vehicle=car, start_at=start, end_at=start + timedelta(days=2))
        self.assertEqual(stale.status, Booking.Status.AWAITING_PAYMENT)
        payment = self.pay(Booking.objects.get(pk=stale.pk))  # confirms the booking in the database
        fresh = Booking.objects.get(pk=stale.pk)
        self.assertEqual(fresh.status, Booking.Status.CONFIRMED)
        expected = preview_refund(fresh, cancelled_by='renter').amount
        self.assertTrue(D('0') < expected < payment.amount)

        cancelled = cancel_booking(stale, user=self.renter, reason='plans changed')  # stale object passed in

        payment.refresh_from_db()
        self.assertEqual(cancelled.status, Booking.Status.CANCELLED)
        self.assertEqual(payment.refunded_amount, expected)
        refund = Refund.objects.get(payment=payment)
        self.assertEqual(refund.reason, Refund.Reason.CANCELLATION)

    def test_stale_confirmed_object_cannot_cancel_a_trip_that_started(self):
        booking = self.book()
        self.pay(booking)
        stale = Booking.objects.get(pk=booking.pk)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.IN_PROGRESS)
        from bookings.services import BookingError

        with self.assertRaises(BookingError):
            cancel_booking(stale, user=self.renter)
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.Status.IN_PROGRESS)


class DeclinedCardRetryTests(MoneyBase):
    def _open_intents(self, booking):
        ids = Payment.objects.filter(booking=booking).values_list('transaction_id', flat=True)
        return [i for i in ids if self.stripe.intents.get(i, {}).get('status') not in ('canceled', 'succeeded')]

    def _decline(self, payment):
        # Stripe keeps the intent open (requires_payment_method) after a decline.
        self.stripe.set_status(payment.transaction_id, 'requires_payment_method')
        process_stripe_event({'id': 'evt_decline', 'type': 'payment_intent.payment_failed',
                              'data': {'object': {'id': payment.transaction_id, 'metadata': {}}}})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)

    def test_same_key_resumes_the_open_intent_after_a_decline(self):
        booking = self.book()
        key = f'pay-{booking.id}'
        first = create_booking_payment(booking=booking, customer=self.renter, idempotency_key=key)
        self._decline(first)

        again = create_booking_payment(booking=booking, customer=self.renter, idempotency_key=key)

        self.assertEqual(again.transaction_id, first.transaction_id)
        self.assertEqual(again.status, Payment.Status.PENDING)
        self.assertTrue(again._provider_data.get('client_secret'))  # noqa: SLF001
        self.assertEqual(self._open_intents(booking), [first.transaction_id])

    def test_same_key_gets_a_new_intent_when_the_old_one_was_cancelled(self):
        booking = self.book()
        key = f'pay-{booking.id}'
        first = create_booking_payment(booking=booking, customer=self.renter, idempotency_key=key)
        self._decline(first)
        self.stripe.set_status(first.transaction_id, 'canceled')

        again = create_booking_payment(booking=booking, customer=self.renter, idempotency_key=key)

        self.assertNotEqual(again.transaction_id, first.transaction_id)
        self.assertEqual(again.idempotency_key, key)
        self.assertTrue(again._provider_data.get('client_secret'))  # noqa: SLF001
        self.assertEqual(self._open_intents(booking), [again.transaction_id])
        first.refresh_from_db()
        self.assertEqual(first.status, Payment.Status.CANCELED)

    def test_new_key_after_decline_does_not_open_a_second_intent(self):
        booking = self.book()
        first = create_booking_payment(booking=booking, customer=self.renter, idempotency_key='k1')
        self._decline(first)

        again = create_booking_payment(booking=booking, customer=self.renter, idempotency_key='k2')

        self.assertEqual(again.transaction_id, first.transaction_id)
        self.assertEqual(self._open_intents(booking), [first.transaction_id])

    def test_retry_through_the_api_returns_a_client_secret(self):
        booking = self.book()
        self.client.force_authenticate(self.renter)
        headers = {'HTTP_IDEMPOTENCY_KEY': f'pay-{booking.id}'}
        res = self.client.post(reverse('payment-list'), {'booking_id': booking.id}, format='json', **headers)
        self.assertEqual(res.status_code, 201, res.data)
        mark_payment_failed(payment=Payment.objects.get(booking=booking))
        res = self.client.post(reverse('payment-list'), {'booking_id': booking.id}, format='json', **headers)
        self.assertIn(res.status_code, (200, 201), res.data)
        self.assertIn('client_secret', str(res.data))


class SettlementNeverGuessedTests(MoneyBase):
    stripe_kwargs = {'settle_currency': 'USD', 'exchange_rate': '0.73'}

    def _cad_booking_paid_before_settlement(self):
        owner, org, car = owner_with_car(country='CA', daily_rate='150.00')
        booking = self.book(car=car)
        self.stripe.settlement_pending = True
        payment = self.pay(booking)
        self.assertEqual(payment.currency, 'CAD')
        self.assertEqual(payment.settlement_currency, '')  # unknown, not guessed as CAD
        self.assertIsNone(payment.exchange_rate)
        return booking, payment

    def _transfers(self):
        return [c for c in self.stripe.calls if c[0] == 'transfer_to_host']

    def test_charge_updated_fills_settlement_then_payout_uses_it(self):
        booking, payment = self._cad_booking_paid_before_settlement()
        self.stripe.settlement_pending = False
        process_stripe_event({'id': 'evt_ch', 'type': 'charge.updated', 'data': {'object': {
            'id': payment.charge_id or f'ch_{payment.transaction_id}', 'object': 'charge',
            'payment_intent': payment.transaction_id, 'balance_transaction': 'txn_1'}}})
        payment.refresh_from_db()
        self.assertEqual((payment.settlement_currency, payment.exchange_rate), ('USD', D('0.73')))

        self.finish_trip(booking)
        self.make_payout_due(payment)
        process_host_payout(payment.id)
        payment.refresh_from_db()
        self.assertEqual((payment.transfer_amount, payment.transfer_currency), (D('186.15'), 'USD'))

    def test_payout_refetches_settlement_when_no_webhook_arrived(self):
        booking, payment = self._cad_booking_paid_before_settlement()
        self.stripe.settlement_pending = False
        self.finish_trip(booking)
        self.make_payout_due(payment)
        process_host_payout(payment.id)
        payment.refresh_from_db()
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.PAID)
        self.assertEqual((payment.transfer_amount, payment.transfer_currency), (D('186.15'), 'USD'))

    def test_payout_is_held_and_admins_alerted_while_settlement_unknown(self):
        booking, payment = self._cad_booking_paid_before_settlement()
        self.finish_trip(booking)
        self.make_payout_due(payment)
        with patch('payments.services.alert_admins') as alert:
            process_host_payout(payment.id)
        payment.refresh_from_db()
        self.assertEqual(self._transfers(), [])
        self.assertTrue(payment.payout_hold)
        self.assertNotEqual(payment.payout_status, Payment.PayoutStatus.PAID)
        alert.assert_called_once()

        # Settlement lands later: charge.updated releases the hold and the payout goes out.
        self.stripe.settlement_pending = False
        process_stripe_event({'id': 'evt_ch2', 'type': 'charge.updated', 'data': {'object': {
            'id': payment.charge_id, 'object': 'charge', 'payment_intent': payment.transaction_id}}})
        payment.refresh_from_db()
        self.assertFalse(payment.payout_hold)
        self.make_payout_due(payment)
        process_host_payout(payment.id)
        payment.refresh_from_db()
        self.assertEqual((payment.transfer_amount, payment.transfer_currency), (D('186.15'), 'USD'))


class RenterInsuranceNeedsReviewTests(MoneyBase):
    def setUp(self):
        super().setUp()
        _, _, self.uninsured = owner_with_car(daily_rate='200.00', insured=False)
        self.booking = self.book(car=self.uninsured)
        self.client.force_authenticate(self.renter)

    def _upload(self):
        return self.client.post(
            reverse('booking-insurance', args=[self.booking.id]),
            {'provider_name': 'Acme Mutual', 'policy_number': 'AM-1',
             'proof_document': SimpleUploadedFile('card.png', PNG, content_type='image/png')},
            format='multipart',
        )

    def _requirements(self):
        return self.client.get(reverse('booking-requirements', args=[self.booking.id])).data

    def _hold(self):
        from payments.services import mark_payment_authorized

        payment = create_booking_payment(booking=self.booking, customer=self.renter)
        self.stripe.set_status(payment.transaction_id, 'requires_capture')
        payment = mark_payment_authorized(payment=payment, transaction_id=payment.transaction_id)
        self.booking.refresh_from_db()
        return payment

    def test_submitted_proof_lets_the_card_be_held_but_not_charged_and_alerts_admins(self):
        # Card hold (2026-12-28): proof under review is enough to hold the card, never to charge it.
        with patch('notifications.services.alert_admins') as alert:
            res = self._upload()
        self.assertEqual(res.status_code, 201, res.data)
        alert.assert_called_once()
        req = self._requirements()
        self.assertFalse(req['insurance_ok'])
        self.assertEqual(req['insurance_status'], 'submitted')
        self.assertEqual(req['blockers'], [])
        self.assertTrue(any('waiting for review' in b.lower() for b in req['approval_blockers']), req)
        payment = self._hold()
        self.assertEqual(payment.status, Payment.Status.AUTHORIZED)
        self.assertEqual(self.booking.status, Booking.Status.HELD)
        self.assertEqual(self.stripe.count('capture_intent'), 0)

    def test_proof_alone_cannot_skip_the_card_step(self):
        # The 20-minute card step is no longer paused during review: dates are held only until the card is.
        self._upload()
        Booking.objects.filter(pk=self.booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        expire_bookings()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.EXPIRED)

    def test_verified_proof_charges_the_held_card(self):
        self._upload()
        self._hold()
        record = BookingInsurance.objects.get(booking=self.booking)
        self.client.force_authenticate(self.admin)
        open_documents(self.client, 'booking-insurance', record.id)
        res = self.client.post(reverse('booking-insurance-verify', args=[record.id]))
        self.assertEqual(res.status_code, 200, res.data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.stripe.count('capture_intent'), 1)

    def test_rejected_proof_releases_the_hold(self):
        self._upload()
        payment = self._hold()
        record = BookingInsurance.objects.get(booking=self.booking)
        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('booking-insurance-reject', args=[record.id]), {'reason': 'Expired card'})
        self.assertEqual(res.status_code, 200, res.data)
        self.booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.DECLINED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)
        self.assertEqual(self.stripe.count('capture_intent'), 0)

    def test_rejected_proof_before_the_card_step_can_be_uploaded_again(self):
        self._upload()
        record = BookingInsurance.objects.get(booking=self.booking)
        self.client.force_authenticate(self.admin)
        self.client.post(reverse('booking-insurance-reject', args=[record.id]), {'reason': 'Expired card'})
        self.client.force_authenticate(self.renter)
        self.assertFalse(self._requirements()['insurance_ok'])
        with self.assertRaises(PaymentError):
            create_booking_payment(booking=self.booking, customer=self.renter)
        self.assertEqual(self._upload().status_code, 201)
        self.assertEqual(self._requirements()['blockers'], [])

    def test_review_pause_ends_at_pickup(self):
        self._upload()
        Booking.objects.filter(pk=self.booking.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1), start_at=timezone.now() - timedelta(minutes=5),
            end_at=timezone.now() + timedelta(days=1),
        )
        expire_bookings()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.EXPIRED)
