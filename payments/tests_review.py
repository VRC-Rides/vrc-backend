"""
Regression tests for the Phase 6 independent review findings on refunds and payouts.
"""

import threading
import time
from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from bookings.models import Booking
from bookings.services import create_booking
from payments.models import Payment
from payments.services import refund_payment
from payments.tasks import process_host_payout
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car

D = Decimal


def _paid_payment(car, renter, *, amount='100.00', owner_share='80.00', intent='pi_review'):
    start = days_from_now(10)
    booking = create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=1))
    return Payment.objects.create(
        customer=renter, organization=car.organization, booking=booking, amount=D(amount), currency='USD',
        status=Payment.Status.SUCCEEDED, gateway=Payment.Gateway.STRIPE, transaction_id=intent,
        charge_id=f'ch_{intent}', host_payout_amount=D(owner_share), commission_amount=D(amount) - D(owner_share),
    )


def _make_due(payment):
    Booking.objects.filter(pk=payment.booking_id).update(status=Booking.Status.COMPLETED,
                                                         completed_at=timezone.now() - timedelta(days=2))
    Payment.objects.filter(pk=payment.pk).update(payout_due_at=timezone.now() - timedelta(hours=1))


class ReversalAfterPartialRefundTests(StripeMixin, APITestCase):
    def test_refund_after_payout_that_followed_a_partial_refund_reverses_the_owner_share(self):
        _, _, car = owner_with_car()
        payment = _paid_payment(car, make_user())
        refund_payment(payment=payment, amount=D('50.00'), idempotency_key='r1')  # late cancel: half back
        _make_due(payment)
        self.assertEqual(process_host_payout(payment.id), 'paid')
        payment.refresh_from_db()
        self.assertEqual(payment.transfer_amount, D('40.00'))  # owner keeps 80% of the 50 kept

        refund_payment(payment=payment, amount=D('50.00'), idempotency_key='r2')  # admin refunds the rest
        payment.refresh_from_db()
        reversals = [kw['amount'] for name, kw in self.stripe.calls if name == 'reverse_transfer']
        self.assertEqual(reversals, [D('40.00')])
        self.assertEqual(payment.transfer_reversed_amount, D('40.00'))  # owner keeps nothing of a full refund


class RefundDuringPayoutRaceTests(StripeMixin, TransactionTestCase):
    """A refund that arrives while the Stripe transfer is in flight must still reverse it."""

    def test_refund_while_transfer_in_flight_is_reversed_not_lost(self):
        _, _, car = owner_with_car()
        payment = _paid_payment(car, make_user(), intent='pi_race')
        _make_due(payment)
        errors = []

        def refund_in_other_connection():
            try:
                refund_payment(payment=Payment.objects.get(pk=payment.pk), amount=D('100.00'),
                               idempotency_key='race-refund')
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        worker = threading.Thread(target=refund_in_other_connection)
        original_transfer = self.stripe.transfer_to_host

        def transfer_with_concurrent_refund(*args, **kwargs):
            worker.start()
            time.sleep(0.5)  # give the refund every chance to run before the transfer is recorded
            return original_transfer(*args, **kwargs)

        self.stripe.transfer_to_host = transfer_with_concurrent_refund
        process_host_payout(payment.id)
        worker.join(timeout=10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])

        payment.refresh_from_db()
        self.assertEqual(payment.refunded_amount, D('100.00'))
        sent = sum((kw['amount'] for name, kw in self.stripe.calls if name == 'transfer_to_host'), D('0'))
        self.assertEqual(payment.transfer_reversed_amount, sent)  # everything sent to the owner is taken back


class PaymentStatusSyncTests(StripeMixin, APITestCase):
    def test_status_check_confirms_a_paid_booking_when_the_webhook_is_late(self):
        _, _, car = owner_with_car()
        renter = make_user()
        start = days_from_now(10)
        booking = create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=1))
        self.client.force_authenticate(renter)
        created = self.client.post('/api/payments/', {'booking_id': booking.id}, format='json').data
        self.stripe.set_status(created['transaction_id'], 'succeeded')  # paid at Stripe, no webhook yet
        res = self.client.get(f"/api/payments/{created['id']}/status/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['status'], Payment.Status.SUCCEEDED)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.stripe.count('charge_customer'), 1)


class PaymentListNamesTheTripTests(StripeMixin, APITestCase):
    def test_owner_sees_the_car_and_dates_of_each_payment(self):
        owner, _, car = owner_with_car()
        payment = _paid_payment(car, make_user(), intent='pi_names')
        self.client.force_authenticate(owner)
        res = self.client.get('/api/payments/')
        self.assertEqual(res.status_code, 200)
        data = res.data['results'] if isinstance(res.data, dict) else res.data
        row = next(r for r in data if r['id'] == payment.id)
        self.assertEqual(row['vehicle_name'], car.name)
        self.assertEqual(row['trip_start'], payment.booking.start_at.isoformat().replace('+00:00', 'Z'))
        self.assertEqual(row['trip_end'], payment.booking.end_at.isoformat().replace('+00:00', 'Z'))
