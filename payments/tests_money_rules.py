"""Money must be right everywhere (finish round, Dec 2026).

Live QA showed the Overview adding the full commission of refunded bookings ($2,370.75 on $3,455 kept) and
booking 86 ($210 paid, $105 refunded) still showing commission $31.50 and payout $178.50. One calculation
(payments/money.py) now feeds the Overview, the admin booking page, the owner's pages, emails and the payout.
"""

from decimal import Decimal as D

from django.urls import reverse

from bookings.services import cancel_booking
from payments.models import Payment
from payments.money import booking_split, payment_split, totals_by_currency
from payments.services import payout_amounts, refund_payment
from trips.tests import TrustBase
from vrcrides.testing import owner_with_car


class MoneyRuleTests(TrustBase):
    def booking_86(self):
        """$210 charged with $31.50 commission and $178.50 for the owner, like booking 86 on QA."""
        payment = self.pay(self.book())
        Payment.objects.filter(pk=payment.pk).update(amount=D('210.00'), commission_amount=D('31.50'),
                                                     host_payout_amount=D('178.50'))
        payment.refresh_from_db()
        return payment

    def test_no_refund_keeps_the_full_commission_and_payout(self):
        s = payment_split(self.booking_86())
        self.assertEqual((s['kept'], s['commission'], s['owner_share']), (D('210.00'), D('31.50'), D('178.50')))

    def test_half_refund_halves_commission_and_payout(self):
        payment = self.booking_86()
        refund_payment(payment=payment, amount=D('105.00'), actor=self.admin)
        payment.refresh_from_db()
        s = payment_split(payment)
        self.assertEqual((s['kept'], s['commission'], s['owner_share']), (D('105.00'), D('15.75'), D('89.25')))
        # The payout really sends the same amount.
        self.assertEqual(payout_amounts(payment)[0], D('89.25'))

    def test_full_refund_shows_zero_for_both(self):
        payment = self.booking_86()
        refund_payment(payment=payment, amount=D('210.00'), actor=self.admin)
        payment.refresh_from_db()
        s = payment_split(payment)
        self.assertEqual((s['kept'], s['commission'], s['owner_share']), (D('0.00'), D('0.00'), D('0.00')))

    def test_several_partial_refunds_add_up(self):
        payment = self.booking_86()
        for amount in ('10.00', '50.00', '45.00'):
            refund_payment(payment=payment, amount=D(amount), actor=self.admin)
        payment.refresh_from_db()
        s = payment_split(payment)
        self.assertEqual((s['refunded'], s['commission'], s['owner_share']), (D('105.00'), D('15.75'), D('89.25')))

    def test_cancellations_by_each_side_use_the_same_calculation(self):
        for role, user in (('renter', self.renter), ('owner', self.owner), ('admin', self.admin)):
            booking = self.book(start_days=20 + len(role))
            payment = self.pay(booking)
            cancel_booking(booking, user=user, reason='Plans changed', as_role=role)
            payment.refresh_from_db()
            booking.refresh_from_db()
            s = payment_split(payment)
            kept = payment.amount - payment.refunded_amount
            self.assertEqual(s['kept'], kept, role)
            self.assertEqual(s['owner_share'], payout_amounts(payment)[0], role)
            if kept == 0:
                self.assertEqual((s['commission'], s['owner_share']), (D('0.00'), D('0.00')), role)
            b = booking_split(booking)
            self.assertEqual((b['commission'], b['owner_share']), (s['commission'], s['owner_share']), role)

    def test_a_card_hold_is_held_not_paid(self):
        self.car.instant_book = False
        self.car.save()
        payment = self.hold(self.book())
        s = payment_split(payment)
        self.assertEqual((s['charged'], s['held'], s['kept']), (D('0.00'), payment.amount, D('0.00')))
        self.client.force_authenticate(self.admin)
        row = self.client.get(reverse('payment-list'), {'booking': payment.booking_id}).data
        row = (row['results'] if isinstance(row, dict) else row)[0]
        self.assertEqual(row['status_text'], 'Held')

    def test_usd_and_cad_are_never_added_together(self):
        usd = self.booking_86()
        _, _, cad_car = owner_with_car(daily_rate='100.00', country='CA', state='ON')
        cad = self.pay(self.book(car=cad_car, start_days=30))
        rows = {r['currency']: r for r in totals_by_currency([usd, cad])}
        self.assertEqual(set(rows), {'USD', 'CAD'})
        self.assertEqual(D(rows['USD']['kept']), D('210.00'))
        self.assertEqual(D(rows['CAD']['kept']), cad.amount)

    def test_overview_counts_commission_on_money_kept(self):
        payment = self.booking_86()
        refund_payment(payment=payment, amount=D('105.00'), actor=self.admin)
        full = self.pay(self.book(start_days=40))
        refund_payment(payment=full, amount=full.amount, actor=self.admin)
        self.client.force_authenticate(self.admin)
        figures = self.client.get(reverse('admin_overview')).data['figures']
        self.assertNotIn('commission', figures)  # the old single-currency figure is gone
        usd = {r['currency']: r for r in figures['currencies']}['USD']
        self.assertEqual(D(usd['kept']), D('105.00'))
        self.assertEqual(D(usd['commission']), D('15.75'))

    def test_admin_booking_shows_money_after_refunds(self):
        payment = self.booking_86()
        refund_payment(payment=payment, amount=D('105.00'), actor=self.admin)
        self.client.force_authenticate(self.admin)
        data = self.client.get(reverse('booking-detail', args=[payment.booking_id])).data
        self.assertEqual(D(data['commission_amount']), D('15.75'))
        self.assertEqual(D(data['owner_payout_amount']), D('89.25'))
        self.assertEqual(D(data['money']['owner_share']), D('89.25'))
        row = self.client.get(reverse('payment-list'), {'booking': payment.booking_id}).data
        row = (row['results'] if isinstance(row, dict) else row)[0]
        self.assertEqual((D(row['split']['commission']), D(row['payout']['amount'])), (D('15.75'), D('89.25')))
        receipt = self.client.get(reverse('booking-receipt', args=[payment.booking_id])).data
        self.assertEqual((D(receipt['commission']), D(receipt['owner_payout'])), (D('15.75'), D('89.25')))

    def test_owner_sees_the_same_payout_as_the_admin(self):
        payment = self.booking_86()
        refund_payment(payment=payment, amount=D('105.00'), actor=self.admin)
        self.client.force_authenticate(self.owner)
        data = self.client.get(reverse('booking-detail', args=[payment.booking_id])).data
        self.assertEqual(D(data['owner_payout_amount']), D('89.25'))

    def test_refunded_comes_from_the_payments_not_a_stale_booking_field(self):
        """Live QA: booking 32 had $420 paid and nothing refunded, yet the app said "Refunded $50" beside a $357
        payout, because the booking row kept an old number. Everyone reads the refund from the payments."""
        from bookings.models import Booking

        payment = self.booking_86()
        Booking.objects.filter(pk=payment.booking_id).update(refund_amount=D('50.00'))
        for user in (self.renter, self.owner, self.admin):
            self.client.force_authenticate(user)
            data = self.client.get(reverse('booking-detail', args=[payment.booking_id])).data
            self.assertEqual(D(data['refund_amount']), D('0.00'), user)
            receipt = self.client.get(reverse('booking-receipt', args=[payment.booking_id])).data
            self.assertEqual(D(receipt['refunded']), D('0.00'), user)
        refund_payment(payment=payment, amount=D('105.00'), actor=self.admin)
        Booking.objects.filter(pk=payment.booking_id).update(refund_amount=D('50.00'))
        self.client.force_authenticate(self.renter)
        data = self.client.get(reverse('booking-detail', args=[payment.booking_id])).data
        self.assertEqual(D(data['refund_amount']), D('105.00'))

    def test_payout_totals_are_per_currency(self):
        self.booking_86()
        self.client.force_authenticate(self.owner)
        res = self.client.get(reverse('payment-list'), {'totals': '1'}).data
        self.assertEqual([r['currency'] for r in res['totals_by_currency']], ['USD'])

    def test_a_lost_dispute_lowers_what_counts_as_paid_to_the_owner(self):
        payment = self.booking_86()
        Payment.objects.filter(pk=payment.pk).update(
            payout_status=Payment.PayoutStatus.PAID, transfer_amount=D('178.50'), transfer_reversed_amount=D('89.25'))
        payment.refresh_from_db()
        rows = totals_by_currency([payment], payouts_paid=[payment])
        self.assertEqual(D(rows[0]['payouts_paid']), D('89.25'))


class EndedWithoutChargeTests(TrustBase):
    def test_a_declined_or_released_booking_shows_zero(self):
        from bookings.services import cancel_booking

        self.car.instant_book = False
        self.car.save()
        booking = self.book()
        self.hold(booking)
        self.assertGreater(booking_split(booking)['owner_share'], 0)  # live request: expected figures
        cancel_booking(booking, user=self.renter, reason='Plans changed')
        booking.refresh_from_db()
        s = booking_split(booking)
        self.assertEqual((s['commission'], s['owner_share']), (D('0.00'), D('0.00')))
