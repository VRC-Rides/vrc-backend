"""Damage claim money (finish round, Dec 2026): sent to the owner automatically, once only, with safe retries;
one claim per trip unless an admin reopens it; never an approval that takes $0."""

from decimal import Decimal
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from adminops.models import AuditLog
from payments.claim_transfers import retry_claim_transfer, send_claim_transfer, send_due_claim_transfers
from payments.models import ClaimTransfer, Deposit
from trips.services import (BookingError, answer_damage_claim, claim_outcome, decide_damage_claim,
                            open_damage_claim, reopen_damage_claim)

from .tests import png
from .tests_stage1 import Stage1Base

D = Decimal


class ClaimMoneyTests(Stage1Base):
    def decided(self, *, outcome='full', amount=None, ask='300'):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D(ask),
                                  photos=[png()])
        answer_damage_claim(claim=claim, user=self.renter, text='Not me.', photos=[png()])
        with self.captureOnCommitCallbacks(execute=True):
            decide_damage_claim(claim=claim, admin=self.admin, outcome=outcome, amount=amount,
                                reason='Photos show it')
        claim.refresh_from_db()
        return booking, claim

    def transfers(self):
        return [c for c in self.stripe.calls if c[0] == 'transfer_to_host']

    def test_approval_sends_the_deposit_money_to_the_owner_once(self):
        booking, claim = self.decided()
        transfer = ClaimTransfer.objects.get(claim=claim)
        self.assertEqual((transfer.status, transfer.amount), (ClaimTransfer.Status.SENT, D('300.00')))
        self.assertEqual(len(self.transfers()), 1)
        # A second sweep, a duplicate task and an admin retry never send it again.
        send_due_claim_transfers()
        send_claim_transfer(transfer.pk)
        retry_claim_transfer(transfer, actor=self.admin, reason='Checking')
        self.assertEqual(len(self.transfers()), 1)

    def test_a_rejected_claim_sends_nothing(self):
        _, claim = self.decided(outcome='reject')
        self.assertFalse(ClaimTransfer.objects.filter(claim=claim).exists())
        self.assertEqual(self.transfers(), [])

    def test_a_failure_is_retried_without_sending_twice(self):
        self.stripe.transfer_lost_response = True  # Stripe makes it, the answer never arrives
        _, claim = self.decided(outcome='part', amount=D('120'))
        transfer = ClaimTransfer.objects.get(claim=claim)
        self.assertEqual(transfer.status, ClaimTransfer.Status.FAILED)
        self.stripe.transfer_lost_response = False
        ClaimTransfer.objects.filter(pk=transfer.pk).update(next_retry_at=timezone.now() - timedelta(minutes=1))
        send_due_claim_transfers()
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, ClaimTransfer.Status.SENT)
        self.assertEqual(len(self.stripe.transfers), 1)  # the earlier transfer was found, not sent again

    def test_a_failure_shows_in_money_with_a_retry(self):
        self.stripe.fail_transfer = True
        _, claim = self.decided()
        transfer = ClaimTransfer.objects.get(claim=claim)
        self.assertEqual(transfer.status, ClaimTransfer.Status.FAILED)
        self.assertTrue(AuditLog.objects.filter(action='alert: Damage claim money not sent').exists())
        self.client.force_authenticate(self.admin)
        rows = self.client.get(reverse('admin_money'), {'kind': 'claim_transfers'}).data['results']
        row = next(r for r in rows if r['id'] == transfer.id)
        self.assertEqual(row['status'], 'failed')
        self.assertIn('retry', row['actions'])
        self.stripe.fail_transfer = False
        res = self.client.post(reverse('admin_money_action', args=['claim_transfers', transfer.id, 'retry']),
                               {'reason': 'Owner fixed the bank account'})
        self.assertEqual(res.status_code, 200, res.data)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, ClaimTransfer.Status.SENT)
        self.assertTrue(AuditLog.objects.filter(action='claim_transfer.retry').exists())

    def test_owner_and_renter_see_the_claim_money(self):
        booking, claim = self.decided(outcome='part', amount=D('120'))
        self.client.force_authenticate(self.owner)
        data = self.client.get(reverse('booking-detail', args=[booking.id])).data
        self.assertEqual(D(data['money']['claim']['taken']), D('120.00'))
        self.assertEqual(data['money']['claim']['transfer_text'], 'Sent to the owner')
        self.assertFalse(data['can_open_claim'])
        self.client.force_authenticate(self.renter)
        data = self.client.get(reverse('booking-detail', args=[booking.id])).data
        self.assertNotIn('money', data)
        self.assertEqual(D(data['claim']['capture_amount']), D('120.00'))
        self.assertEqual(data['claim']['decision_note'], 'Photos show it')

    def test_no_second_claim_after_a_decision_until_an_admin_reopens(self):
        booking, claim = self.decided(outcome='reject')
        with self.assertRaisesMessage(BookingError, 'already decided'):
            open_damage_claim(booking=booking, user=self.owner, description='More', amount=D('50'), photos=[png()])
        with self.assertRaisesMessage(BookingError, 'reason'):
            reopen_damage_claim(claim=claim, admin=self.admin, reason=' ')
        reopen_damage_claim(claim=claim, admin=self.admin, reason='New photos arrived')
        claim.refresh_from_db()
        self.assertEqual(claim.status, 'open')
        entry = AuditLog.objects.get(action='damage_claim.reopen')
        self.assertEqual(entry.reason, 'New photos arrived')

    def test_a_claim_that_took_money_cannot_be_reopened(self):
        _, claim = self.decided()
        with self.assertRaisesMessage(BookingError, 'taken only once'):
            reopen_damage_claim(claim=claim, admin=self.admin, reason='Again')

    def test_reopen_through_the_admin_api(self):
        _, claim = self.decided(outcome='reject')
        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('admin_claim_reopen', args=[claim.id]), {'reason': 'New photos'})
        self.assertEqual(res.status_code, 200, res.data)
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('admin_claim_reopen', args=[claim.id]), {'reason': 'Me'})
        self.assertEqual(res.status_code, 403)

    def test_no_approval_that_takes_zero(self):
        booking = self.completed()
        Deposit.objects.filter(booking=booking).delete()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('150'),
                                  photos=[png()])
        for outcome in ('full', 'part'):
            with self.assertRaisesMessage(BookingError, 'No deposit is held'):
                claim_outcome(claim, outcome, D('50'))
        from trips.serializers import DamageClaimSerializer

        self.assertEqual(DamageClaimSerializer(claim).data['outcomes'], ['reject'])


class ClaimMoneyReviewTests(Stage1Base):
    decided = ClaimMoneyTests.decided
    transfers = ClaimMoneyTests.transfers
    """Independent review, finish round."""

    def test_a_suspended_owner_or_open_dispute_holds_the_claim_money(self):
        from payments.models import Payment

        from accounts.models import User

        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('300'),
                                  photos=[png()])
        answer_damage_claim(claim=claim, user=self.renter, text='Not me.', photos=[png()])
        User.objects.filter(pk=self.owner.pk).update(suspended_at=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='Photos show it')
        transfer = ClaimTransfer.objects.get(claim=claim)
        self.assertNotEqual(transfer.status, ClaimTransfer.Status.SENT)
        self.assertIn('suspended', transfer.last_error)
        self.assertEqual(self.transfers(), [])
        User.objects.filter(pk=self.owner.pk).update(suspended_at=None)
        Payment.objects.filter(booking=claim.booking).update(dispute_status='open')
        send_claim_transfer(transfer.pk)
        transfer.refresh_from_db()
        self.assertIn('dispute', transfer.last_error)
        self.assertEqual(self.transfers(), [])

    def test_automatic_retries_are_spread_over_days(self):
        from payments.claim_transfers import retry_delay

        self.assertLess(retry_delay(1), timedelta(hours=1))
        self.assertGreaterEqual(sum((retry_delay(n) for n in range(1, 6)), timedelta()), timedelta(days=2))

    def test_a_claim_hold_is_not_offered_for_release(self):
        booking = self.completed()
        open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])
        self.client.force_authenticate(self.admin)
        rows = self.client.get(reverse('admin_money'), {'kind': 'payouts', 'status': 'on_hold'}).data['results']
        row = next(r for r in rows if r['booking']['id'] == booking.id)
        self.assertNotIn('release', row['actions'])
