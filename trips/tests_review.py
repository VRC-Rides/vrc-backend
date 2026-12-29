"""Fixes from the independent review of the big round (Dec 2026)."""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.utils import timezone

from bookings.models import Booking
from payments.models import Payment
from trips.models import TripCheck
from trips.services import BookingError, _advance, correct_reading, decide_damage_claim, open_damage_claim

from .tests import png
from .tests_stage1 import IN, OUT, Stage1Base

D = Decimal


class ReviewFixTests(Stage1Base):
    def test_a_claim_never_replaces_a_suspension_hold(self):
        booking = self.completed()
        Payment.objects.filter(booking=booking).update(payout_hold=True,
                                                       payout_hold_reason='Owner account suspended')
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'),
                                  photos=[png()])
        self.assertEqual(Payment.objects.get(booking=booking).payout_hold_reason, 'Owner account suspended')
        from trips.services import answer_damage_claim

        answer_damage_claim(claim=claim, user=self.renter, text='Not me.', photos=[png()])
        decide_damage_claim(claim=claim, admin=self.admin, outcome='reject', reason='No proof')
        payment = Payment.objects.get(booking=booking)
        self.assertEqual((payment.payout_hold, payment.payout_hold_reason), (True, 'Owner account suspended'))

    def test_the_second_of_two_same_moment_records_does_not_error(self):
        booking = self.confirmed()
        self.check(booking, self.renter)
        real = __import__('trips.services', fromlist=['step_state']).step_state

        def other_request_started_it(b, kind):
            Booking.objects.filter(pk=b.pk).update(status=Booking.Status.IN_PROGRESS)
            return real(b, kind)

        self.check(booking, self.owner)  # starts the trip
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.CONFIRMED)
        with mock.patch('trips.services.step_state', side_effect=other_request_started_it):
            result = _advance(booking, IN)
        self.assertEqual(result.status, Booking.Status.IN_PROGRESS)

    def test_a_corrected_return_reading_cannot_go_below_pickup(self):
        booking = self.started()
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(days=2),
                                                     end_at=timezone.now() + timedelta(minutes=5))
        booking.refresh_from_db()
        check = self.check(booking, self.renter, kind=OUT, odometer=1200)
        with self.assertRaisesMessage(BookingError, 'lower than the pickup reading'):
            correct_reading(check=check, user=self.renter, odometer=900, note='Typo')
        self.assertEqual(TripCheck.objects.get(pk=check.pk).odometer, 1200)


    def test_taking_the_deposit_sends_it_to_the_owner(self):
        # Finish round: the money now goes to the owner automatically (it used to be an admin to-do alert).
        from payments.models import ClaimTransfer
        from trips.services import answer_damage_claim

        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'),
                                  photos=[png()])
        answer_damage_claim(claim=claim, user=self.renter, text='Not me.', photos=[png()])
        with self.captureOnCommitCallbacks(execute=True):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='Photos show it')
        transfer = ClaimTransfer.objects.get(claim=claim)
        self.assertEqual((transfer.amount, transfer.status), (D('100.00'), ClaimTransfer.Status.SENT))

    def test_a_claim_without_a_deposit_says_nothing_can_be_taken(self):
        # Live QA, Dec 2026: "up to $0 can be taken from the deposit" on a car with no deposit.
        from adminops.models import AuditLog
        from payments.models import Deposit
        from trips.serializers import DamageClaimSerializer

        booking = self.completed()
        Deposit.objects.filter(booking=booking).delete()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('150'),
                                  photos=[png()])
        body = AuditLog.objects.get(action='alert: Damage claim opened').metadata['body']
        self.assertIn('No deposit is held, so nothing can be taken through VRC Rides.', body)
        self.assertNotIn('$0', body)
        self.assertNotIn('deposit release', body)
        self.assertEqual(D(DamageClaimSerializer(claim).data['deposit_takeable']), 0)
