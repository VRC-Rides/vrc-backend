"""Payouts page: the amount is what will really be sent (after refunds), 'No payout' where nothing is due,
a released card hold is never shown as a charge, totals by state, and a filter."""

from decimal import Decimal as D

from django.urls import reverse

from bookings.services import cancel_booking
from payments.models import Payment
from payments.payout_view import payout_view
from payments.services import payout_amounts, refund_payment
from trips.tests import TrustBase


class PayoutViewTests(TrustBase):
    def test_amount_matches_the_function_that_sends_the_money_after_a_refund(self):
        payment = self.pay(self.book())
        self.assertEqual(payout_view(payment)['state'], 'upcoming')
        self.assertEqual(D(payout_view(payment)['amount']), payout_amounts(payment)[0])
        refund_payment(payment=payment, amount=D('50.00'), actor=self.admin)
        payment.refresh_from_db()
        self.assertEqual(D(payout_view(payment)['amount']), payout_amounts(payment)[0])
        self.assertLess(D(payout_view(payment)['amount']), payment.host_payout_amount)

    def test_released_hold_is_no_charge_and_no_payout(self):
        self.car.instant_book = False  # a request: the card is only held while the owner decides
        self.car.save()
        booking = self.book()
        payment = self.hold(booking)
        self.assertEqual(payment.status, Payment.Status.AUTHORIZED)
        cancel_booking(booking, user=self.renter, reason='Plans changed')
        payment.refresh_from_db()
        view = payout_view(payment)
        self.assertEqual((view['state'], view['amount'], view['charged']), ('none', '0.00', '0.00'))
        self.assertIn('No payout', view['text'])

    def test_totals_and_filter_for_the_owner_only(self):
        paid = self.pay(self.book(start_days=10))
        self.pay(self.book(start_days=20))
        Payment.objects.filter(pk=paid.pk).update(payout_hold=True, payout_hold_reason='Payment disputed')
        self.client.force_authenticate(self.owner)
        res = self.client.get(reverse('payment-list'), {'totals': '1'})
        self.assertEqual(res.status_code, 200)
        totals = res.data['totals']
        self.assertGreater(D(totals['upcoming']), 0)
        self.assertGreater(D(totals['on_hold']), 0)
        res = self.client.get(reverse('payment-list'), {'payout': 'on_hold'})
        self.assertEqual([r['id'] for r in res.data['results']], [paid.id])
        self.assertIn('On hold', res.data['results'][0]['payout']['text'])
        self.client.force_authenticate(self.renter)
        mine = self.client.get(reverse('payment-list')).data
        mine = mine['results'] if isinstance(mine, dict) else mine
        self.assertTrue(all('payout' not in r for r in mine))


class PayoutViewReviewTests(TrustBase):
    """Review, Dec 2026: an active card hold is not 'released'; paid amounts add up in one currency."""

    def test_active_card_hold_is_not_called_released(self):
        self.car.instant_book = False
        self.car.save()
        payment = self.hold(self.book())
        view = payout_view(payment)
        self.assertEqual((view['state'], view['amount']), ('none', '0.00'))
        self.assertNotIn('released', view['text'])
        self.assertIn('held', view['text'])

    def test_paid_amount_is_in_the_charge_currency(self):
        payment = self.pay(self.book())
        share = payout_amounts(payment)[0]
        Payment.objects.filter(pk=payment.pk).update(
            payout_status=Payment.PayoutStatus.PAID, transfer_amount=share * D('0.70'), transfer_reversed_amount=0)
        payment.refresh_from_db()
        self.assertEqual(D(payout_view(payment)['amount']), share)
