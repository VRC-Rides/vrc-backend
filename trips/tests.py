"""
Phase 3 tests: trust and launch safety (identity, private documents, licence
rules, insurance, check-in/out, damage claims, deposit capture, reviews, gate).
"""

import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from bookings.models import Booking
from bookings.services import BookingError, create_booking, mark_completed, transition
from insurance.models import BookingInsurance
from payments.models import Deposit, Payment
from payments.services import PaymentError, create_booking_payment, mark_payment_succeeded
from payments.tasks import manage_deposits, release_due_payouts
from trips.models import DamageClaim, Review
from users.models import DriverLicense, KYCProfile
from vrcrides.testing import StripeMixin, days_from_now, make_car, make_org, make_user, owner_with_car, open_documents

D = Decimal
from vrcrides.testing import REAL_PNG as PNG  # noqa: E402


def png(name='photo.png'):
    return SimpleUploadedFile(name, PNG, content_type='image/png')


def pdf(name='doc.pdf'):
    return SimpleUploadedFile(name, b'%PDF-1.4 test', content_type='application/pdf')


class TrustBase(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self._media = tempfile.mkdtemp(prefix='vrc-private-')
        override = override_settings(PRIVATE_MEDIA_ROOT=self._media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self._media, True)
        self.owner, self.org, self.car = owner_with_car(daily_rate='200.00')
        self.renter = make_user()
        self.admin = make_user(admin=True)

    def book(self, car=None, start_days=10, nights=2, user=None):
        start = days_from_now(start_days)
        return create_booking(user=user or self.renter, vehicle=car or self.car, start_at=start,
                              end_at=start + timedelta(days=nights))

    def hold(self, booking):
        """The card step: Stripe reports the card held (authorized, not charged)."""
        from payments.services import mark_payment_authorized

        payment = create_booking_payment(booking=booking, customer=booking.user)
        self.stripe.set_status(payment.transaction_id, 'requires_capture')
        return mark_payment_authorized(payment=payment, transaction_id=payment.transaction_id)

    def pay(self, booking):
        payment = create_booking_payment(booking=booking, customer=booking.user)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        return mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)

    def licence(self, user, *, status=DriverLicense.Status.APPROVED, dob=date(1980, 1, 1), expiry=None):
        return DriverLicense.objects.create(
            user=user, legal_name='Test Renter', license_number='D1234567', issuing_country='US',
            issuing_region='ID', expiry_date=expiry or (timezone.now().date() + timedelta(days=900)),
            date_of_birth=dob, status=status,
        )


class OwnerVerificationTests(TrustBase):
    def submit(self, user):
        self.client.force_authenticate(user)
        return self.client.post(reverse('kycprofile-list'), {
            'document_type': 'drivers_license', 'document_number': 'X99887766', 'legal_name': 'Pat Owner',
            'id_document': pdf('passport scan Pat.pdf'), 'ownership_document': pdf('title.pdf'),
        }, format='multipart')

    def test_documents_are_private_and_only_owner_or_admin_can_download(self):
        newbie = make_user()
        res = self.submit(newbie)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotIn('id_document', res.data)  # never a URL
        self.assertTrue(res.data['has_id_document'])
        self.assertEqual(res.data['document_number_masked'][-4:], '7766')
        profile = KYCProfile.objects.get(user=newbie)
        self.assertNotIn('Pat', profile.id_document.name)  # original file name (PII) not kept
        url = reverse('kycprofile-document', args=[profile.id, 'id_document'])

        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_authenticate(newbie)
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['Cache-Control'], 'private, no-store')
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_rejected_files_must_be_documents(self):
        self.client.force_authenticate(make_user())
        res = self.client.post(reverse('kycprofile-list'), {
            'document_type': 'passport', 'document_number': 'A1',
            'id_document': SimpleUploadedFile('x.exe', b'MZ', content_type='application/x-msdownload'),
        }, format='multipart')
        self.assertEqual(res.status_code, 400)

    def test_deny_needs_reason_then_resubmit_then_approve_verifies_garage(self):
        newbie = make_user()
        org = make_org(newbie, approved=False)
        self.submit(newbie)
        profile = KYCProfile.objects.get(user=newbie)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(reverse('kycprofile-deny', args=[profile.id]), {}).status_code, 400)
        res = self.client.post(reverse('kycprofile-deny', args=[profile.id]), {'reason': 'Photo is blurry'})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['status'], 'rejected')

        self.client.force_authenticate(newbie)
        res = self.client.post(reverse('kycprofile-resubmit'), {'id_document': pdf()}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'pending')
        self.assertEqual(res.data['submission_count'], 2)
        self.assertEqual(res.data['rejection_reason'], '')
        # Cannot resubmit while pending.
        res = self.client.post(reverse('kycprofile-resubmit'), {'id_document': pdf()}, format='multipart')
        self.assertEqual(res.status_code, 400)

        self.client.force_authenticate(self.admin)
        open_documents(self.client, 'kyc', profile.id)
        self.assertEqual(self.client.post(reverse('kycprofile-approve', args=[profile.id])).status_code, 200)
        org.refresh_from_db()
        newbie.refresh_from_db()
        self.assertTrue(org.is_verified)
        self.assertTrue(newbie.is_kyc_verified)

    def test_unverified_owner_car_cannot_be_booked(self):
        owner = make_user()
        org = make_org(owner, approved=False)
        car = make_car(org)
        with self.assertRaises(BookingError):
            self.book(car=car)
        self.client.force_authenticate(None)
        data = self.client.get(reverse('vehicle-list')).data
        ids = [v['id'] for v in (data['results'] if isinstance(data, dict) else data)]
        self.assertNotIn(car.id, ids)


class LicenceRuleTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.car.drive_mode = 'self_drive'
        self.car.min_renter_age = 25
        self.car.save()

    def test_self_drive_needs_a_licence_to_hold_and_an_approved_one_to_charge(self):
        # Card hold (2026-12-28): a submitted licence lets the card be held; only approval lets it be charged.
        from trips.eligibility import renter_blockers

        booking = self.book()
        with self.assertRaises(PaymentError):
            create_booking_payment(booking=booking, customer=self.renter)
        lic = self.licence(self.renter, status=DriverLicense.Status.PENDING)
        self.assertIsNotNone(create_booking_payment(booking=booking, customer=self.renter))
        self.assertTrue(any('approved' in b for b in renter_blockers(booking)))
        lic.status = DriverLicense.Status.REJECTED
        lic.save()
        with self.assertRaises(PaymentError):
            create_booking_payment(booking=booking, customer=self.renter)
        lic.status = DriverLicense.Status.APPROVED
        lic.save()
        self.assertEqual(renter_blockers(booking), [])

    def test_age_is_checked_on_pickup_day(self):
        booking = self.book(start_days=10)
        pickup = booking.start_at.date()
        # Turns 25 the day after pickup: too young.
        self.licence(self.renter, dob=date(pickup.year - 25, pickup.month, pickup.day) + timedelta(days=1))
        self.client.force_authenticate(self.renter)
        res = self.client.get(reverse('booking-requirements', args=[booking.id]))
        self.assertTrue(any('at least 25' in b for b in res.data['blockers']), res.data)

    def test_licence_must_be_valid_through_return(self):
        booking = self.book(start_days=10, nights=3)
        self.licence(self.renter, expiry=booking.start_at.date() + timedelta(days=1))
        with self.assertRaisesMessage(PaymentError, 'valid through the return date'):
            create_booking_payment(booking=booking, customer=self.renter)

    def test_chauffeur_only_car_needs_no_licence(self):
        self.car.drive_mode = 'chauffeur_only'
        self.car.save()
        booking = self.book()
        self.assertIsNotNone(create_booking_payment(booking=booking, customer=self.renter))

    def test_licence_api_masks_number_and_rejects_foreign_or_expired(self):
        self.client.force_authenticate(self.renter)
        base = {'legal_name': 'R', 'license_number': 'D7654321', 'issuing_region': 'ON',
                'date_of_birth': '1985-05-05', 'front_image': png()}
        res = self.client.post(reverse('license-list'), {**base, 'issuing_country': 'IN',
                                                         'expiry_date': '2030-01-01'}, format='multipart')
        self.assertEqual(res.status_code, 400)
        res = self.client.post(reverse('license-list'), {**base, 'front_image': png(), 'issuing_country': 'CA',
                                                         'expiry_date': '2020-01-01'}, format='multipart')
        self.assertEqual(res.status_code, 400)
        res = self.client.post(reverse('license-list'), {**base, 'front_image': png(), 'issuing_country': 'CA',
                                                         'expiry_date': '2030-01-01'}, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotIn('license_number', res.data)
        self.assertTrue(res.data['license_number_masked'].endswith('4321'))
        self.assertEqual(res.data['status'], 'pending')


class InsuranceTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.bare_car = make_car(self.org, insured=False, make='Ford', model='Bronco')

    def test_uninsured_booking_needs_proof_to_hold_and_verification_to_charge(self):
        from trips.eligibility import renter_blockers

        booking = self.book(car=self.bare_car)
        with self.assertRaisesMessage(PaymentError, 'proof of your own insurance'):
            create_booking_payment(booking=booking, customer=self.renter)
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('booking-insurance', args=[booking.id]),
                               {'provider_name': 'My Insurer', 'policy_number': 'P1', 'proof_document': pdf()},
                               format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        # Uploaded proof lets the card be held; it is charged only after an admin verifies it.
        self.assertIsNotNone(create_booking_payment(booking=booking, customer=self.renter))
        self.assertTrue(any('waiting for review' in b for b in renter_blockers(booking)))

        record = BookingInsurance.objects.get(booking=booking)
        self.client.force_authenticate(self.admin)
        open_documents(self.client, 'booking-insurance', record.id)
        res = self.client.post(reverse('booking-insurance-verify', args=[record.id]))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(renter_blockers(booking), [])

        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('booking-insurance-reject', args=[record.id]), {'reason': 'Expired card'})
        self.assertEqual(res.status_code, 200)
        self.client.force_authenticate(self.renter)
        res = self.client.get(reverse('booking-requirements', args=[booking.id]))
        self.assertFalse(res.data['insurance_ok'])

    def test_owner_cannot_upload_renter_proof_and_others_cannot_download(self):
        booking = self.book(car=self.bare_car)
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-insurance', args=[booking.id]),
                               {'provider_name': 'X', 'proof_document': pdf()}, format='multipart')
        self.assertEqual(res.status_code, 403)
        self.client.force_authenticate(self.renter)
        self.client.post(reverse('booking-insurance', args=[booking.id]),
                         {'provider_name': 'X', 'proof_document': pdf()}, format='multipart')
        record = BookingInsurance.objects.get(booking=booking)
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(reverse('booking-insurance-document', args=[record.id])).status_code, 404)
        # Live QA, Dec 2026: the car's owner could open the renter's proof. The owner sees the status, not the file.
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(reverse('booking-insurance-document', args=[record.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('booking-insurance-detail', args=[record.id])).status_code, 200)
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.get(reverse('booking-insurance-document', args=[record.id])).status_code, 200)

    def test_verified_owner_policy_covers_booking(self):
        booking = self.book()
        self.client.force_authenticate(self.renter)
        res = self.client.get(reverse('booking-requirements', args=[booking.id]))
        self.assertTrue(res.data['insurance_ok'])
        self.assertEqual(BookingInsurance.objects.get(booking=booking).source, 'owner_policy')

    def test_owner_policy_flow_pending_until_admin_verifies(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('policy-list'), {
            'vehicle': self.bare_car.id, 'policy_number': 'OWN-1', 'provider_name': 'Classic Co',
            'coverage_amount': '250000', 'active_from': str(timezone.now().date()),
            'active_to': str(timezone.now().date() + timedelta(days=365)), 'document': pdf(),
        }, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['status'], 'pending')
        booking = self.book(car=self.bare_car)
        self.client.force_authenticate(self.renter)
        self.assertFalse(self.client.get(reverse('booking-requirements', args=[booking.id])).data['insurance_ok'])
        self.client.force_authenticate(self.admin)
        open_documents(self.client, 'policies', res.data['id'])
        verified = self.client.post(reverse('policy-verify', args=[res.data['id']]))
        self.assertEqual(verified.status_code, 200, verified.data)
        self.assertEqual(verified.data['status'], 'verified')
        self.client.force_authenticate(self.renter)
        self.assertTrue(self.client.get(reverse('booking-requirements', args=[booking.id])).data['insurance_ok'])

    def test_owner_cannot_attach_policy_to_someone_elses_car(self):
        _, _, other_car = owner_with_car()
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('policy-list'), {
            'vehicle': other_car.id, 'policy_number': 'OWN-2', 'provider_name': 'X', 'coverage_amount': '1',
            'active_from': '2026-01-01', 'active_to': '2027-01-01',
        }, format='multipart')
        self.assertEqual(res.status_code, 400)


class CheckInOutTests(TrustBase):
    def test_both_sides_record_pickup_and_return_and_photos_stay_private(self):
        booking = self.book(start_days=1)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=1),
                                                     end_at=timezone.now() + timedelta(days=2))
        self.pay(booking)
        url = reverse('booking-checks', args=[booking.id])
        photos = {'photos': [png('a.png'), png('b.png'), png('c.png')], 'photo_kinds': ['car', 'car', 'odometer']}
        self.client.force_authenticate(self.renter)
        res = self.client.post(url, {'kind': 'check_in', 'odometer': 45210, 'fuel_level': 80,
                                     'notes': 'Small chip on bumper', **photos}, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual([p['kind'] for p in res.data['photos']], ['car', 'car', 'odometer'])
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)  # the renter alone never starts the trip
        res2 = self.client.post(url, {'kind': 'check_in', 'confirm': 'true'}, format='multipart')
        self.assertEqual(res2.status_code, 400)  # nothing from the owner to confirm, and already recorded

        photo_url = reverse('trip_photo', args=['check', res.data['photo_ids'][0]])
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(photo_url).status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(photo_url).status_code, 200)
        self.assertEqual(self.client.post(url, {'kind': 'check_in', 'confirm': 'true'}, format='multipart')
                         .status_code, 201)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)

        self.client.force_authenticate(self.renter)
        res = self.client.post(url, {'kind': 'check_out', 'odometer': 45400, 'fuel_level': 60, **photos,
                                     'photos': [png('d.png'), png('e.png'), png('f.png')], 'early_return_ok': 'true'},
                               format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.IN_PROGRESS)  # the renter's return alone does not end it
        self.client.force_authenticate(self.owner)
        res = self.client.post(url, {'kind': 'check_out', 'confirm': 'true', 'early_return_ok': 'true'},
                               format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.COMPLETED)

    def test_check_in_not_before_confirmation(self):
        booking = self.book(start_days=1)
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('booking-checks', args=[booking.id]),
                               {'kind': 'check_in', 'odometer': 1, 'fuel_level': 50}, format='multipart')
        self.assertEqual(res.status_code, 400)


class DamageClaimTests(TrustBase):
    def completed_with_deposit(self, deposit='300'):
        self.car.security_deposit = D(deposit)
        self.car.save()
        booking = self.book(start_days=1, nights=2)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=5),
                                                     end_at=timezone.now() + timedelta(days=2))
        booking.refresh_from_db()
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        payment = self.pay(booking)
        manage_deposits()  # hold placed (pickup within 24h)
        transition(booking.id, Booking.Status.IN_PROGRESS, actor=None, actor_role='system')
        booking.refresh_from_db()
        mark_completed(booking, actor=None)
        booking.refresh_from_db()
        return booking, payment

    def test_claim_pauses_payout_and_deposit_then_admin_captures(self):
        booking, payment = self.completed_with_deposit()
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-damage-claim', args=[booking.id]), {
            'description': 'Scratched door', 'amount_requested': '150.00', 'photos': [png()],
        }, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        payment.refresh_from_db()
        self.assertTrue(payment.payout_hold)

        # Due dates pass: neither the payout nor the deposit release happens while the claim is open.
        Payment.objects.filter(pk=payment.pk).update(payout_due_at=timezone.now() - timedelta(minutes=1))
        Deposit.objects.filter(booking=booking).update(release_after=timezone.now() - timedelta(minutes=1))
        self.assertEqual(release_due_payouts(), 0)
        manage_deposits()
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)

        claim = DamageClaim.objects.get(booking=booking)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(reverse('damage-claim-decide', args=[claim.id]),
                                          {'outcome': 'full', 'reason': 'x'}).status_code, 403)
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('damage-claim-decide', args=[claim.id]),
                               {'outcome': 'part', 'amount': '120.00', 'reason': 'Agreed'})
        self.assertEqual(res.status_code, 200, res.data)
        deposit = Deposit.objects.get(booking=booking)
        self.assertEqual(deposit.status, Deposit.Status.CAPTURED)
        self.assertEqual(deposit.captured_amount, D('120.00'))
        self.assertEqual(deposit.capture_approved_by, self.admin)
        payment.refresh_from_db()
        self.assertFalse(payment.payout_hold)
        self.assertEqual(release_due_payouts(), 1)

    def test_claim_window_is_48_hours_and_renter_cannot_claim(self):
        booking, _ = self.completed_with_deposit()
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('booking-damage-claim', args=[booking.id]),
                               {'description': 'x', 'amount_requested': '10'}, format='multipart')
        self.assertEqual(res.status_code, 400)
        Booking.objects.filter(pk=booking.pk).update(completed_at=timezone.now() - timedelta(hours=49),
                                                     start_at=timezone.now() - timedelta(days=4),
                                                     end_at=timezone.now() - timedelta(hours=49))
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('booking-damage-claim', args=[booking.id]),
                               {'description': 'x', 'amount_requested': '10'}, format='multipart')
        self.assertEqual(res.status_code, 400)
        self.assertIn('48 hours', str(res.data))

    def test_capture_cannot_exceed_deposit(self):
        booking, _ = self.completed_with_deposit(deposit='100')
        self.client.force_authenticate(self.owner)
        self.client.post(reverse('booking-damage-claim', args=[booking.id]),
                         {'description': 'x', 'amount_requested': '500', 'photos': [png()]}, format='multipart')
        claim = DamageClaim.objects.get(booking=booking)
        DamageClaim.objects.filter(pk=claim.pk).update(answer_due_at=timezone.now() - timedelta(minutes=1))
        self.client.force_authenticate(self.admin)
        res = self.client.post(reverse('damage-claim-decide', args=[claim.id]),
                               {'outcome': 'part', 'amount': '300', 'reason': 'x'})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Deposit.objects.get(booking=booking).status, Deposit.Status.AUTHORIZED)
        res = self.client.post(reverse('damage-claim-decide', args=[claim.id]), {'outcome': 'full', 'reason': 'x'})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Deposit.objects.get(booking=booking).captured_amount, D('100'))


class ReviewTests(TrustBase):
    def completed(self):
        booking = self.book()
        self.pay(booking)
        transition(booking.id, Booking.Status.IN_PROGRESS, actor=None, actor_role='system')
        booking.refresh_from_db()
        mark_completed(booking, actor=None)
        booking.refresh_from_db()
        return booking

    def test_one_review_per_side_and_only_after_completion(self):
        pending = self.book(start_days=20)
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.post(reverse('booking-reviews', args=[pending.id]),
                                          {'rating': 5}).status_code, 400)
        booking = self.completed()
        res = self.client.post(reverse('booking-reviews', args=[booking.id]), {'rating': 5, 'comment': 'Lovely car'})
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.client.post(reverse('booking-reviews', args=[booking.id]),
                                          {'rating': 4}).status_code, 400)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(reverse('booking-reviews', args=[booking.id]),
                                          {'rating': 4}).status_code, 201)
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.post(reverse('booking-reviews', args=[booking.id]),
                                          {'rating': 1}).status_code, 403)
        self.assertEqual(Review.objects.filter(booking=booking).count(), 2)

        self.client.force_authenticate(None)
        res = self.client.get(reverse('review-list'), {'user': self.owner.id})
        rows = res.data['results'] if isinstance(res.data, dict) else res.data
        self.assertEqual(len(rows), 1)
        self.assertNotIn('email', str(res.data))
        car = self.client.get(reverse('vehicle-detail', args=[self.car.id])).data
        self.assertEqual(car['owner']['review_count'], 1)

    def test_review_window_closes_after_30_days(self):
        booking = self.completed()
        Booking.objects.filter(pk=booking.pk).update(completed_at=timezone.now() - timedelta(days=31))
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.post(reverse('booking-reviews', args=[booking.id]),
                                          {'rating': 5}).status_code, 400)


class AdminListTests(TrustBase):
    def test_admin_only_lists(self):
        for name in ('refund-list', 'dispute-list'):
            self.client.force_authenticate(self.renter)
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
            self.client.force_authenticate(self.admin)
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        # Members see only their own verification records; admins filter the queue by status.
        KYCProfile.objects.create(user=make_user(), document_type='passport', document_number='1')
        self.client.force_authenticate(self.renter)
        rows = self.client.get(reverse('kycprofile-list')).data
        self.assertEqual(len(rows['results'] if isinstance(rows, dict) else rows), 0)
        self.client.force_authenticate(self.admin)
        rows = self.client.get(reverse('kycprofile-list'), {'status': 'pending'}).data
        self.assertEqual(len(rows['results'] if isinstance(rows, dict) else rows), 1)
