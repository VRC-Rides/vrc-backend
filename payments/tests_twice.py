"""Money actions sent twice (double click, two tabs, a retried request) happen once: pay, cancel and refund, a new
deposit card, and a claim decision. Each one locks its row and checks the state again inside the lock."""

from datetime import timedelta
from decimal import Decimal as D

from django.urls import reverse
from django.utils import timezone

from adminops.models import AuditLog
from bookings.models import Booking
from bookings.services import BookingError, cancel_booking
from notifications.models import NotificationTask
from payments.models import Deposit, Payment, Refund
from payments.services import PaymentError, mark_payment_succeeded, replace_deposit_card
from trips.models import DamageClaim
from trips.services import BookingError as TripError, decide_damage_claim, open_damage_claim
from trips.tests import png
from trips.tests_stage1 import Stage1Base


class MoneyTwiceTests(Stage1Base):
    def test_payment_confirmed_twice_charges_and_emails_once(self):
        booking = self.book(start_days=10)
        payment = self.pay(booking)
        mark_payment_succeeded(payment=Payment.objects.get(pk=payment.pk), transaction_id=payment.transaction_id)
        self.assertEqual(Payment.objects.filter(booking=booking, status=Payment.Status.SUCCEEDED).count(), 1)
        sent = NotificationTask.objects.filter(user=self.renter, payload__event='payment_succeeded').count()
        self.assertEqual(sent, 1)

    def test_cancel_twice_refunds_once(self):
        booking = self.book(start_days=10)
        self.pay(booking)
        cancel_booking(booking, user=self.renter, reason='Plans changed')
        with self.assertRaises(BookingError):
            cancel_booking(Booking.objects.get(pk=booking.pk), user=self.renter, reason='Plans changed')
        self.assertLessEqual(Refund.objects.filter(payment__booking=booking).count(), 1)
        payment = Payment.objects.get(booking=booking)
        self.assertLessEqual(payment.refunded_amount, payment.amount)

    def test_cancel_api_twice_answers_the_second_with_an_error(self):
        booking = self.book(start_days=10)
        self.pay(booking)
        self.client.force_authenticate(self.renter)
        url = reverse('booking-cancel', args=[booking.id])
        self.assertEqual(self.client.post(url, {'reason': 'Plans changed'}).status_code, 200)
        self.assertEqual(self.client.post(url, {'reason': 'Plans changed'}).status_code, 400)
        self.assertLessEqual(Refund.objects.filter(payment__booking=booking).count(), 1)

    def test_admin_refund_sent_twice_with_one_key_refunds_once(self):
        booking = self.book(start_days=10)
        payment = self.pay(booking)
        self.client.force_authenticate(self.admin)
        url = reverse('payment-refund', args=[payment.pk])
        key = f'admin-refund-{booking.id}-same-page'
        first = self.client.post(url, {'amount': '50.00', 'note': 'Goodwill'}, HTTP_IDEMPOTENCY_KEY=key)
        second = self.client.post(url, {'amount': '50.00', 'note': 'Goodwill'}, HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(first.status_code, 200)
        self.assertIn(second.status_code, (200, 400))
        self.assertEqual(Refund.objects.filter(payment=payment).count(), 1)
        self.assertEqual(Payment.objects.get(pk=payment.pk).refunded_amount, D('50.00'))

    def test_new_deposit_card_twice_places_one_hold(self):
        booking = self.confirmed()
        Deposit.objects.filter(booking=booking).update(status=Deposit.Status.FAILED)
        replace_deposit_card(booking, user=self.renter, payment_method_id='pm_new')
        with self.assertRaises(PaymentError):
            replace_deposit_card(booking, user=self.renter, payment_method_id='pm_new')
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual(deposit.status, Deposit.Status.AUTHORIZED)
        held = NotificationTask.objects.filter(user=self.renter, payload__event='deposit_held').count()
        self.assertEqual(held, 1)

    def test_claim_decided_twice_takes_the_deposit_once(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('200'),
                                  photos=[png()])
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        decide_damage_claim(claim=DamageClaim.objects.get(pk=claim.pk), admin=self.admin, outcome='full',
                            reason='Photos match')
        with self.assertRaises(TripError):
            decide_damage_claim(claim=DamageClaim.objects.get(pk=claim.pk), admin=self.admin, outcome='full',
                                reason='Photos match')
        self.assertEqual(Deposit.objects.get(booking=booking).captured_amount, D('200'))
        self.assertEqual(AuditLog.objects.filter(action='damage_claim.decide').count(), 1)

    def test_claim_decision_api_twice(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('200'),
                                  photos=[png()])
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        self.client.force_authenticate(self.admin)
        url = reverse('damage-claim-decide', args=[claim.id])
        body = {'outcome': 'part', 'amount': '50', 'reason': 'Small dent'}
        self.assertEqual(self.client.post(url, body).status_code, 200)
        self.assertEqual(self.client.post(url, body).status_code, 400)
        self.assertEqual(Deposit.objects.get(booking=booking).captured_amount, D('50'))
