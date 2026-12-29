"""Card hold (2026-12-28): the card is held at checkout and charged only when owner, license and insurance are
approved. Refused or not answered in time: the hold and the dates are released."""

from datetime import date, timedelta

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from bookings.models import Booking
from bookings.services import cancel_booking, create_booking
from bookings.tasks import expire_bookings
from insurance.models import BookingInsurance
from payments.models import Payment
from payments.services import create_booking_payment, mark_payment_failed, process_stripe_event
from users.models import DriverLicense, ReviewStatus
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car, stripe_error, open_documents


def licence(user, status=ReviewStatus.PENDING, *, born=1980, expires=None):
    return DriverLicense.objects.create(
        user=user, legal_name='Rita Renter', license_number='D1234567', issuing_country='US', issuing_region='ID',
        expiry_date=expires or date(timezone.now().year + 5, 1, 1), date_of_birth=date(born, 1, 1), status=status)


def local_return_day(booking):
    """The return day as the car's clock shows it (the rule compares the license with this, not the UTC date)."""
    from zoneinfo import ZoneInfo

    return booking.end_at.astimezone(ZoneInfo(booking.vehicle.timezone or 'UTC')).date()


class HoldBase(StripeMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.owner, self.org, self.car = owner_with_car(drive_mode='self_drive', instant=True)
        self.renter = make_user()
        self.admin = make_user(admin=True)

    def book(self, car=None, days=3):
        return create_booking(user=self.renter, vehicle=car or self.car, start_at=days_from_now(days),
                              end_at=days_from_now(days + 2))

    def hold(self, booking):
        payment = create_booking_payment(booking=booking, customer=self.renter)
        self.stripe.set_status(payment.transaction_id, 'requires_capture')
        process_stripe_event({'type': 'payment_intent.amount_capturable_updated',
                              'data': {'object': {'id': payment.transaction_id, 'metadata': {'kind': 'rental'}}}})
        payment.refresh_from_db()
        booking.refresh_from_db()
        return payment


class CardHoldTests(HoldBase):
    def test_new_bookings_start_at_the_short_card_step(self):
        booking = self.book()
        self.assertEqual(booking.status, Booking.Status.AWAITING_PAYMENT)
        self.assertLessEqual(booking.expires_at, timezone.now() + timedelta(minutes=21))

    def test_request_to_book_cars_also_start_at_the_card_step_without_owner_approval(self):
        _, _, car = owner_with_car(instant=False)
        booking = self.book(car)
        self.assertEqual(booking.status, Booking.Status.AWAITING_PAYMENT)
        self.assertIsNone(booking.owner_approved_at)

    def test_intent_uses_manual_capture(self):
        licence(self.renter)
        create_booking_payment(booking=self.book(), customer=self.renter)
        self.assertEqual(self.stripe.calls[-1][1]['capture_method'], 'manual')

    def test_card_cannot_be_held_without_a_license_for_a_self_drive_car(self):
        with self.assertRaisesMessage(ValueError, "Add your driver's license"):
            create_booking_payment(booking=self.book(), customer=self.renter)

    def test_first_time_renter_finishes_in_one_visit_card_held_not_charged(self):
        licence(self.renter)  # submitted, not yet approved
        booking = self.book()
        payment = self.hold(booking)
        self.assertEqual(payment.status, Payment.Status.AUTHORIZED)
        self.assertEqual(booking.status, Booking.Status.HELD)
        self.assertEqual(self.stripe.count('capture_intent'), 0)
        # the approval deadline replaces the 20-minute card step
        self.assertGreater(booking.expires_at, timezone.now() + timedelta(hours=23))

    def test_license_approval_charges_the_held_card(self):
        lic = licence(self.renter)
        booking = self.book()
        self.hold(booking)
        client = APIClient()
        client.force_authenticate(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            open_documents(client, 'licenses', lic.id)
            response = client.post(f'/api/licenses/{lic.id}/approve/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(Payment.objects.get(booking=booking).status, Payment.Status.SUCCEEDED)
        self.assertEqual(self.stripe.count('capture_intent'), 1)

    def test_refused_license_releases_hold_and_dates(self):
        lic = licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        client = APIClient()
        client.force_authenticate(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            client.post(f'/api/licenses/{lic.id}/deny/', {'reason': 'Blurry photo'}, format='json')
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.DECLINED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)
        self.assertEqual(self.stripe.intents[payment.transaction_id]['status'], 'canceled')
        self.assertEqual(self.stripe.count('capture_intent'), 0)
        # the dates are free again
        other = make_user()
        create_booking(user=other, vehicle=self.car, start_at=booking.start_at, end_at=booking.end_at)

    def test_approved_renter_on_instant_car_is_charged_at_once(self):
        licence(self.renter, ReviewStatus.APPROVED)
        booking = self.book()
        self.hold(booking)
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_owner_approval_car_waits_for_owner_then_charges(self):
        _, _, car = owner_with_car(instant=False)
        car_owner = car.organization.owner
        booking = self.book(car)
        self.hold(booking)
        self.assertEqual(booking.status, Booking.Status.HELD)
        client = APIClient()
        client.force_authenticate(car_owner)
        response = client.get(f'/api/bookings/{booking.id}/')
        self.assertTrue(response.data['can_accept'])
        self.assertEqual(response.data['awaiting'], ['owner'])
        response = client.post(f'/api/bookings/{booking.id}/accept/')
        self.assertEqual(response.status_code, 200, response.data)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_owner_decline_releases_hold(self):
        _, _, car = owner_with_car(instant=False)
        booking = self.book(car)
        payment = self.hold(booking)
        client = APIClient()
        client.force_authenticate(car.organization.owner)
        client.post(f'/api/bookings/{booking.id}/decline/', {'reason': 'Car in the shop'}, format='json')
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.DECLINED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)

    def test_not_approved_in_time_releases_hold(self):
        licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        stats = expire_bookings()
        self.assertEqual(stats['holds_expired'], 1)
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)

    def test_card_step_not_done_in_time_frees_the_dates(self):
        licence(self.renter)
        booking = self.book()
        create_booking_payment(booking=booking, customer=self.renter)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        expire_bookings()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)

    def test_card_held_just_before_the_sweep_is_kept(self):
        licence(self.renter)
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        self.stripe.set_status(payment.transaction_id, 'requires_capture')  # webhook not arrived yet
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        expire_bookings()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.HELD)

    def test_cancel_while_waiting_releases_hold_without_charge(self):
        licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        cancel_booking(booking, user=self.renter)
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)
        self.assertEqual(self.stripe.count('refund_payment'), 0)

    def test_declined_card_can_try_again_on_the_same_intent(self):
        licence(self.renter)
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.renter)
        mark_payment_failed(payment=payment)
        again = create_booking_payment(booking=booking, customer=self.renter)
        self.assertEqual(again.id, payment.id)
        self.assertEqual(again.status, Payment.Status.PENDING)

    def test_double_click_after_hold_returns_same_payment(self):
        licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        again = create_booking_payment(booking=booking, customer=self.renter)
        self.assertEqual(again.id, payment.id)
        self.assertEqual(Payment.objects.filter(booking=booking).count(), 1)

    def test_hold_expired_at_the_bank_frees_the_dates(self):
        lic = licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        self.stripe.capture_error = stripe_error('The authorization expired.')
        self.stripe.capture_error_status = 'canceled'
        lic.status = ReviewStatus.APPROVED
        lic.save()
        expire_bookings()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(Payment.objects.get(pk=payment.pk).status, Payment.Status.CANCELED)

    def test_too_young_on_pickup_day_cannot_hold(self):
        _, _, car = owner_with_car(drive_mode='self_drive', min_renter_age=30)
        licence(self.renter, born=timezone.now().year - 22)
        with self.assertRaisesMessage(ValueError, 'at least 30'):
            create_booking_payment(booking=self.book(car), customer=self.renter)

    def test_license_expiring_before_return_cannot_hold(self):
        booking = self.book()
        licence(self.renter, expires=local_return_day(booking) - timedelta(days=1))
        with self.assertRaisesMessage(ValueError, 'valid through the return date'):
            create_booking_payment(booking=booking, customer=self.renter)


class InsuranceHoldTests(HoldBase):
    def setUp(self):
        super().setUp()
        self.owner, self.org, self.car = owner_with_car(instant=True, insured=False)

    def test_needs_own_insurance_proof_before_hold(self):
        with self.assertRaisesMessage(ValueError, 'proof of your own insurance'):
            create_booking_payment(booking=self.book(), customer=self.renter)

    def test_submitted_proof_holds_then_verification_charges(self):
        booking = self.book()
        record = BookingInsurance.objects.create(booking=booking, source=BookingInsurance.Source.RENTER_PROOF,
                                                 status=BookingInsurance.Status.SUBMITTED, provider_name='Acme')
        self.hold(booking)
        self.assertEqual(booking.status, Booking.Status.HELD)
        client = APIClient()
        client.force_authenticate(self.admin)
        open_documents(client, 'booking-insurance', record.id)
        client.post(f'/api/booking-insurance/{record.id}/verify/')
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)

    def test_rejected_proof_releases_hold(self):
        booking = self.book()
        record = BookingInsurance.objects.create(booking=booking, source=BookingInsurance.Source.RENTER_PROOF,
                                                 status=BookingInsurance.Status.SUBMITTED, provider_name='Acme')
        payment = self.hold(booking)
        client = APIClient()
        client.force_authenticate(self.admin)
        client.post(f'/api/booking-insurance/{record.id}/reject/', {'reason': 'Expired card'}, format='json')
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.DECLINED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)


class AdminLicenseOrderTests(HoldBase):
    def test_waiting_licenses_first_with_deadline(self):
        plain = licence(make_user())
        lic = licence(self.renter)
        booking = self.book()
        self.hold(booking)
        client = APIClient()
        client.force_authenticate(self.admin)
        rows = client.get('/api/licenses/?status=pending').data
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertEqual(rows[0]['id'], lic.id)
        self.assertIsNotNone(rows[0]['hold_deadline'])
        self.assertIn(plain.id, [r['id'] for r in rows])


class HoldWordingTests(HoldBase):
    def test_hold_text_says_it_plainly(self):
        licence(self.renter)
        booking = self.book()
        client = APIClient()
        client.force_authenticate(self.renter)
        data = client.get(f'/api/bookings/{booking.id}/').data
        self.assertRegex(data['hold_text'], r"^We hold \$[\d,]+(?:\.\d\d)? now and charge it once your driver's license is checked\. No owner approval is needed\.$")
        self.assertTrue(data['pickup_text'].endswith('Mountain time'))
        self.assertEqual(data['timezone_label'], 'Mountain time')
        self.assertNotIn('America/', data['pickup_text'])


@override_settings(BOOKINGS_REQUIRE_INSURANCE=True)
class TimezoneLabelTests(TestCase):
    def test_labels(self):
        from vrcrides.timezones import timezone_label

        for zone, label in [('America/Boise', 'Mountain time'), ('America/Phoenix', 'Mountain time'),
                            ('America/Los_Angeles', 'Pacific time'), ('America/Chicago', 'Central time'),
                            ('America/New_York', 'Eastern time'), ('America/Toronto', 'Eastern time'),
                            ('America/Halifax', 'Atlantic time'), ('America/St_Johns', 'Newfoundland time'),
                            ('America/Regina', 'Central time'), ('America/Anchorage', 'Alaska time'),
                            ('Pacific/Honolulu', 'Hawaii time'), ('America/Vancouver', 'Pacific time')]:
            self.assertEqual(timezone_label(zone), label, zone)



class ReviewFixTests(HoldBase):
    """Findings of the independent review (28 Dec 2026)."""

    def test_late_failed_webhook_does_not_undo_a_held_card(self):
        licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        process_stripe_event({'type': 'payment_intent.payment_failed',
                              'data': {'object': {'id': payment.transaction_id, 'metadata': {'kind': 'rental'}}}})
        process_stripe_event({'type': 'charge.failed', 'data': {'object': {'payment_intent': payment.transaction_id}}})
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.AUTHORIZED)

    def test_approval_after_the_deadline_never_charges(self):
        lic = licence(self.renter)
        booking = self.book()
        payment = self.hold(booking)
        Booking.objects.filter(pk=booking.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        lic.status = ReviewStatus.APPROVED
        lic.save()
        from payments.services import capture_held_booking

        self.assertIsNone(capture_held_booking(booking.id))
        expire_bookings()
        booking.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.EXPIRED)
        self.assertEqual(payment.status, Payment.Status.CANCELED)
        self.assertEqual(self.stripe.count('capture_intent'), 0)

    def test_license_expiring_before_return_is_not_charged_even_if_approved(self):
        lic = licence(self.renter)
        booking = self.book()
        self.hold(booking)
        lic.status = ReviewStatus.APPROVED
        lic.expiry_date = local_return_day(booking) - timedelta(days=1)
        lic.save()
        from trips.eligibility import awaiting

        self.assertIn('license', awaiting(booking))

    def test_old_request_accepted_counts_as_owner_approval(self):
        _, _, car = owner_with_car(instant=False)
        booking = self.book(car)
        Booking.objects.filter(pk=booking.pk).update(status='requested', owner_approved_at=None,
                                                     expires_at=timezone.now() + timedelta(hours=5))
        booking.refresh_from_db()
        from bookings.services import accept_request

        accepted = accept_request(booking, actor=car.organization.owner)
        self.assertEqual(accepted.status, Booking.Status.AWAITING_PAYMENT)
        self.assertIsNotNone(accepted.owner_approved_at)
