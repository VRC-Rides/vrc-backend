"""Deposit hold, two-sided pickup and return, and damage claims (big round, Dec 2026).

Found on live QA: a booking went from pickup to completed with no deposit hold; the renter alone started a trip
11 hours early with no photos; a claim disappeared after refresh; $900 was accepted against a $500 deposit.
"""

from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from adminops.models import AuditLog
from bookings.models import Booking
from bookings.services import BookingError, cancel_booking
from bookings.tasks import advance_trips
from notifications.models import NotificationTask
from payments.models import Deposit, Payment
from payments.services import PaymentError, replace_deposit_card
from payments.tasks import manage_deposits
from trips.models import DamageClaim, TripCheck, TripFollowUp
from trips.services import (accept_difference, answer_damage_claim, claim_outcome, correct_reading,
                            decide_damage_claim, open_damage_claim, record_check)
from trips.tasks import trip_follow_ups

from .tests import TrustBase, png

D = Decimal
IN, OUT = TripCheck.Kind.CHECK_IN, TripCheck.Kind.CHECK_OUT


def photos():
    """Two of the car and one of the odometer."""
    return [png('front.png'), png('back.png'), png('odometer.png')], ['car', 'car', 'odometer']


class Stage1Base(TrustBase):
    def confirmed(self, *, deposit='500', hours_to_pickup=1, nights=2):
        self.car.security_deposit = D(deposit)
        self.car.save()
        booking = self.book(start_days=3, nights=nights)
        start = timezone.now() + timedelta(hours=hours_to_pickup)
        Booking.objects.filter(pk=booking.pk).update(start_at=start, end_at=start + timedelta(days=nights))
        booking.refresh_from_db()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.payment = self.pay(booking)
        booking.refresh_from_db()
        return booking

    def check(self, booking, user, kind=IN, odometer=1000, fuel=60, **extra):
        files, kinds = photos()
        return record_check(booking=booking, user=user, kind=kind, odometer=odometer, fuel_level=fuel,
                            photos=files, photo_kinds=kinds, **extra)

    def started(self, **kwargs):
        booking = self.confirmed(**kwargs)
        self.check(booking, self.renter)
        self.check(booking, self.owner)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)
        return booking

    def completed(self, booking=None, **kwargs):
        booking = booking or self.started(**kwargs)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(days=2),
                                                     end_at=timezone.now() + timedelta(minutes=10))
        booking.refresh_from_db()
        self.check(booking, self.renter, OUT, odometer=1200)
        self.check(booking, self.owner, OUT, odometer=1200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.COMPLETED)
        return booking


class DepositHoldTests(Stage1Base):
    def test_hold_is_placed_at_once_when_confirmed_inside_the_window(self):
        booking = self.confirmed(hours_to_pickup=3)
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)

    def test_hold_waits_for_the_window_when_pickup_is_far(self):
        self.car.security_deposit = D('500')
        self.car.save()
        booking = self.book(start_days=10)
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.pay(booking)
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual(deposit.status, Deposit.Status.SCHEDULED)
        self.client.force_authenticate(self.renter)
        data = self.client.get(reverse('booking-detail', args=[booking.id])).data
        self.assertEqual(data['deposit_state'], 'will_hold')
        self.assertIn('We will hold the $500 deposit on your card on ', data['deposit_text'])

    def test_trip_cannot_start_without_the_hold_and_a_new_card_fixes_it(self):
        booking = self.confirmed()
        Deposit.objects.filter(booking=booking).update(status=Deposit.Status.FAILED)
        self.check(booking, self.renter)
        self.check(booking, self.owner)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED, 'no trip without the deposit hold')
        self.client.force_authenticate(self.owner)
        data = self.client.get(reverse('booking-detail', args=[booking.id])).data
        self.assertEqual(data['trip_steps']['pickup']['missing'], ['deposit'])
        self.assertIn('Do not hand over the car', data['deposit_text'])
        # The renter adds another card: the hold is placed and the trip starts.
        replace_deposit_card(booking, user=self.renter, payment_method_id='pm_new')
        booking.refresh_from_db()
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)

    def test_new_card_is_refused_after_the_pickup_time_and_owner_cancels_under_renter_rules(self):
        booking = self.confirmed()
        Deposit.objects.filter(booking=booking).update(status=Deposit.Status.FAILED)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(minutes=5))
        booking.refresh_from_db()
        with self.assertRaises(PaymentError):
            replace_deposit_card(booking, user=self.renter, payment_method_id='pm_new')
        booking = cancel_booking(booking, user=self.owner, reason='No deposit hold')
        # The renter's normal rules: within 24 hours of pickup on the default policy, not a full refund.
        self.assertLess(booking.refund_amount, booking.total_amount)

    def test_hold_is_renewed_while_a_claim_is_open(self):
        booking = self.completed()
        open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])
        Deposit.objects.filter(booking=booking).update(authorized_at=timezone.now() - timedelta(hours=150),
                                                       release_after=timezone.now() - timedelta(hours=1))
        stats = manage_deposits()
        self.assertEqual(stats['reauthorized'], 1)
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)


    def test_failed_renewal_during_a_claim_keeps_the_earlier_hold_so_the_claim_can_be_decided(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'),
                                  photos=[png()])
        deposit = Deposit.objects.get(booking=booking)
        old = deposit.payment_intent_id
        Deposit.objects.filter(pk=deposit.pk).update(authorized_at=timezone.now() - timedelta(hours=150),
                                                     release_after=timezone.now() - timedelta(hours=1))
        self.stripe.fail_hold = True
        manage_deposits()
        deposit.refresh_from_db()
        self.assertEqual((deposit.status, deposit.payment_intent_id), (Deposit.Status.AUTHORIZED, old))
        self.assertTrue(deposit.last_error)
        # The trip is over: the owner is not told "do not hand over the car".
        self.assertFalse(NotificationTask.objects.filter(user=self.owner,
                                                         payload__event='owner_deposit_declined').exists())
        self.stripe.fail_hold = False
        answer_damage_claim(claim=claim, user=self.renter, text='It was there before.', photos=[png()])
        decided = decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='Photos show it')
        self.assertEqual(decided.status, DamageClaim.Status.APPROVED)


class PickupReturnTests(Stage1Base):
    def test_one_side_alone_never_starts_the_trip_and_nothing_starts_by_itself(self):
        booking = self.confirmed()
        self.check(booking, self.renter)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(hours=3))
        advance_trips()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_pickup_opens_two_hours_before_and_needs_photos(self):
        booking = self.confirmed(hours_to_pickup=3)
        with self.assertRaisesMessage(BookingError, '2 hours before'):
            self.check(booking, self.renter)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=1))
        booking.refresh_from_db()
        with self.assertRaisesMessage(BookingError, 'photos of the car'):
            record_check(booking=booking, user=self.renter, kind=IN, odometer=1, fuel_level=50,
                         photos=[png()], photo_kinds=['car'])
        with self.assertRaisesMessage(BookingError, 'fuel level'):
            files, kinds = photos()
            record_check(booking=booking, user=self.renter, kind=IN, odometer=1, photos=files, photo_kinds=kinds)

    def test_other_side_can_confirm_and_differing_readings_need_both(self):
        booking = self.confirmed()
        self.check(booking, self.renter, odometer=1000)
        self.check(booking, self.owner, odometer=1100)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        accept_difference(booking=booking, user=self.renter, kind=IN)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        accept_difference(booking=booking, user=self.owner, kind=IN)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)

    def test_confirming_copies_the_reading_without_photos(self):
        booking = self.confirmed()
        self.check(booking, self.owner, odometer=1500)
        check = record_check(booking=booking, user=self.renter, kind=IN, confirm=True)
        self.assertEqual((check.odometer, check.confirms_other), (1500, True))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)

    def test_return_reading_below_pickup_needs_a_correction_that_keeps_the_original(self):
        booking = self.started()
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() - timedelta(days=2),
                                                     end_at=timezone.now())
        booking.refresh_from_db()
        with self.assertRaisesMessage(BookingError, 'lower than the pickup reading'):
            self.check(booking, self.renter, OUT, odometer=900)
        pickup = TripCheck.objects.get(booking=booking, kind=IN, party='renter')
        with self.assertRaisesMessage(BookingError, 'Say why'):
            correct_reading(check=pickup, user=self.renter, odometer=800, note='')
        TripCheck.objects.filter(booking=booking, kind=IN, party='owner').update(odometer=800)
        corrected = correct_reading(check=pickup, user=self.renter, odometer=800, note='Typed one digit wrong')
        self.assertEqual((corrected.odometer, corrected.original_odometer), (800, 1000))
        self.check(booking, self.renter, OUT, odometer=900)

    def test_early_return_needs_a_clear_confirmation(self):
        booking = self.started()
        with self.assertRaisesMessage(BookingError, 'before the planned return time'):
            self.check(booking, self.renter, OUT, odometer=1100)
        self.check(booking, self.renter, OUT, odometer=1100, early_return_ok=True)

    @override_settings(PICKUP_REMINDER_MINUTES=30, PICKUP_ADMIN_ALERT_MINUTES=60)
    def test_one_sided_pickup_reminds_after_30_minutes_then_alerts_admin_once(self):
        booking = self.confirmed()
        self.check(booking, self.renter)
        first = TripCheck.objects.get(booking=booking).created_at
        self.assertEqual(trip_follow_ups(now=first + timedelta(minutes=10))['reminders'], 0)
        self.assertEqual(trip_follow_ups(now=first + timedelta(minutes=31))['reminders'], 1)
        self.assertEqual(trip_follow_ups(now=first + timedelta(minutes=32))['reminders'], 0)
        self.assertEqual(trip_follow_ups(now=first + timedelta(minutes=61))['alerts'], 1)
        self.assertEqual(trip_follow_ups(now=first + timedelta(minutes=90))['alerts'], 0)
        self.assertEqual(set(TripFollowUp.objects.filter(booking=booking).values_list('key', flat=True)),
                         {'pickup-reminder', 'pickup-admin'})


class DamageClaimFlowTests(Stage1Base):
    def test_claim_only_after_return_with_a_photo_and_one_at_a_time(self):
        booking = self.started()
        with self.assertRaisesMessage(BookingError, 'after the return'):
            open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])
        booking = self.completed(booking)
        with self.assertRaisesMessage(BookingError, 'photo'):
            open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'))
        open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])
        with self.assertRaisesMessage(BookingError, 'already open'):
            open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])

    def test_claim_stays_on_the_booking_for_both_sides(self):
        booking = self.completed()
        open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('900'), photos=[png()])
        for user in (self.owner, self.renter):
            self.client.force_authenticate(user)
            data = self.client.get(reverse('booking-detail', args=[booking.id])).data
            self.assertEqual(data['claim']['amount_requested'], '900.00')
            self.assertEqual(data['claim']['deposit_takeable'], '500.00')
            self.assertEqual(len(data['claim']['photos']), 1)
        self.client.force_authenticate(self.owner)
        self.assertFalse(self.client.get(reverse('booking-detail', args=[booking.id])).data['can_open_claim'])

    def test_decision_waits_for_the_answer_or_the_answer_time(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'),
                                  photos=[png()])
        with self.assertRaisesMessage(BookingError, 'Wait for the renter'):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='Photos show it')
        answer_damage_claim(claim=claim, user=self.renter, text='It was there before.', photos=[png()])
        claim.refresh_from_db()
        self.assertEqual(claim.photos.filter(by='renter').count(), 1)
        decided = decide_damage_claim(claim=claim, admin=self.admin, outcome='reject', reason='Pickup photos show it')
        self.assertEqual(decided.status, DamageClaim.Status.REJECTED)
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)

    def test_never_more_than_the_deposit_and_part_approval_and_reasons(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('900'),
                                  photos=[png()])
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        claim.refresh_from_db()
        preview = claim_outcome(claim, 'full')
        self.assertEqual((preview['renter_pays'], preview['owner_receives']), (D('500'), D('500')))
        self.assertEqual(preview['status'], DamageClaim.Status.PARTLY_APPROVED, 'capped at the deposit')
        with self.assertRaisesMessage(BookingError, 'Only up to'):
            claim_outcome(claim, 'part', D('600'))
        with self.assertRaisesMessage(BookingError, 'reason'):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='part', amount=D('200'), reason=' ')
        decided = decide_damage_claim(claim=claim, admin=self.admin, outcome='part', amount=D('200'),
                                      reason='Repair quote was lower')
        self.assertEqual((decided.status, decided.capture_amount), (DamageClaim.Status.PARTLY_APPROVED, D('200')))
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual((deposit.status, deposit.captured_amount), (Deposit.Status.CAPTURED, D('200')))
        entry = AuditLog.objects.get(action='damage_claim.decide')
        self.assertEqual((entry.actor, entry.object_id, entry.reason), (self.admin, str(claim.id),
                                                                        'Repair quote was lower'))
        with self.assertRaisesMessage(BookingError, 'already decided'):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='again')

    def test_no_deposit_means_nothing_can_be_approved(self):
        booking = self.completed()
        Deposit.objects.filter(booking=booking).update(status=Deposit.Status.RELEASED)
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'),
                                  photos=[png()])
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        claim.refresh_from_db()
        with self.assertRaisesMessage(BookingError, 'nothing can be taken'):
            decide_damage_claim(claim=claim, admin=self.admin, outcome='full', reason='x')

    def test_payout_waits_while_the_claim_is_open(self):
        booking = self.completed()
        open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('100'), photos=[png()])
        self.assertTrue(Payment.objects.get(booking=booking).payout_hold)

    def test_api_answer_preview_and_decide(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('300'),
                                  photos=[png()])
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('damage-claim-answer', args=[claim.id]),
                               {'text': 'Not me', 'photos': [png()]}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        self.client.force_authenticate(self.admin)
        res = self.client.get(reverse('damage-claim-preview', args=[claim.id]), {'outcome': 'part', 'amount': '100'})
        self.assertEqual(res.data['renter_pays'], '100.00')
        self.assertEqual(res.data['deposit_released'], '400.00')
        res = self.client.post(reverse('damage-claim-decide', args=[claim.id]),
                               {'outcome': 'full', 'reason': 'Clear photos'})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'approved')

    def test_admin_sees_the_whole_case_and_the_parties_do_not(self):
        booking = self.completed()
        claim = open_damage_claim(booking=booking, user=self.owner, description='Dent', amount=D('300'),
                                  photos=[png()])
        self.client.force_authenticate(self.owner)
        res = self.client.get(reverse('damage-claim-detail', args=[claim.id]))
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.data['case'])
        self.assertTrue(res.data['answer_due_text'])
        self.assertEqual(res.data['timezone'], booking.vehicle.timezone)  # the car's zone, never UTC
        self.assertNotEqual(res.data['timezone'], 'UTC')
        self.client.force_authenticate(self.admin)
        case = self.client.get(reverse('damage-claim-detail', args=[claim.id])).data['case']
        self.assertEqual(case['renter']['id'], self.renter.id)
        self.assertEqual(case['owner']['id'], self.owner.id)
        self.assertEqual(case['deposit']['amount'], '500.00')
        self.assertEqual(set(case['checks']['pickup']), {'renter', 'owner'})
        self.assertEqual(case['checks']['return']['renter']['odometer'], 1200)
