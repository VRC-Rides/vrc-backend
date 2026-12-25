"""Account deletion (blocked while anything is open) and "download my data"."""

import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import User
from bookings.models import Booking
from marketplace.models import Favorite, Offer, SaleListing, SavedSearch
from messaging.models import Conversation, Message
from payments.models import Dispute, Payment
from trips.models import DamageClaim
from users.models import DriverLicense, KYCProfile
from vrcrides.testing import days_from_now, make_user, owner_with_car

JPEG = b'\xff\xd8\xff\xe0' + b'0' * 64


def _booking(renter, car, status=Booking.Status.COMPLETED, days=-10):
    start = days_from_now(days)
    return Booking.objects.create(
        user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=2), status=status,
        total_amount=Decimal('400.00'), currency='USD',
    )


class DeletionBase(APITestCase):
    def setUp(self):
        cache.clear()
        self._private = tempfile.mkdtemp(prefix='vrc-private-')
        self._media = tempfile.mkdtemp(prefix='vrc-media-')
        override = override_settings(PRIVATE_MEDIA_ROOT=self._private, MEDIA_ROOT=self._media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self._private, True)
        self.addCleanup(shutil.rmtree, self._media, True)
        self.owner, self.org, self.car = owner_with_car(year=1977, make='Pontiac', model='Firebird')
        self.renter = make_user('renter@test.com', first_name='Rita', last_name='Renter', phone_number='5551234567')
        self.client.force_authenticate(self.renter)

    def delete(self, password='Pass@12345', confirm='DELETE', client=None):
        return (client or self.client).post('/api/account/delete/', {'password': password, 'confirm': confirm},
                                            format='json')


class DeletionBlockerTests(DeletionBase):
    def test_nothing_open_means_can_delete(self):
        _booking(self.renter, self.car)
        response = self.client.get('/api/account/deletion-check/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {'can_delete': True, 'blockers': []})

    def test_open_trip_blocks_renter_and_owner(self):
        _booking(self.renter, self.car, status=Booking.Status.CONFIRMED, days=5)
        check = self.client.get('/api/account/deletion-check/').data
        self.assertFalse(check['can_delete'])
        self.assertEqual([b['code'] for b in check['blockers']], ['open_trips'])
        response = self.delete()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data['code'], 'deletion_blocked')
        self.assertTrue(User.objects.get(pk=self.renter.pk).is_active)
        self.client.force_authenticate(self.owner)
        self.assertIn('open_trips', [b['code'] for b in self.client.get('/api/account/deletion-check/').data['blockers']])

    def test_pending_payout_blocks_owner(self):
        booking = _booking(self.renter, self.car)
        Payment.objects.create(booking=booking, customer=self.renter, organization=self.org, amount=Decimal('400'),
                               currency='USD', status=Payment.Status.SUCCEEDED,
                               payout_status=Payment.PayoutStatus.PENDING, host_payout_amount=Decimal('340'))
        self.client.force_authenticate(self.owner)
        codes = [b['code'] for b in self.client.get('/api/account/deletion-check/').data['blockers']]
        self.assertEqual(codes, ['pending_payouts'])
        # The renter is not blocked by the owner's payout.
        self.client.force_authenticate(self.renter)
        self.assertTrue(self.client.get('/api/account/deletion-check/').data['can_delete'])

    def test_open_claim_and_dispute_block(self):
        booking = _booking(self.renter, self.car)
        DamageClaim.objects.create(booking=booking, opened_by=self.owner, description='Dent',
                                   amount_requested=Decimal('100'))
        payment = Payment.objects.create(booking=booking, customer=self.renter, organization=self.org,
                                         amount=Decimal('400'), currency='USD', status=Payment.Status.SUCCEEDED,
                                         payout_status=Payment.PayoutStatus.PAID)
        Dispute.objects.create(payment=payment, stripe_dispute_id='dp_1', status='needs_response')
        codes = [b['code'] for b in self.client.get('/api/account/deletion-check/').data['blockers']]
        self.assertEqual(codes, ['open_claims', 'open_disputes'])

    def test_closed_dispute_does_not_block(self):
        booking = _booking(self.renter, self.car)
        payment = Payment.objects.create(booking=booking, customer=self.renter, organization=self.org,
                                         amount=Decimal('400'), currency='USD', status=Payment.Status.SUCCEEDED,
                                         payout_status=Payment.PayoutStatus.PAID)
        Dispute.objects.create(payment=payment, stripe_dispute_id='dp_2', status='won')
        self.assertTrue(self.client.get('/api/account/deletion-check/').data['can_delete'])


class DeletionTests(DeletionBase):
    def test_wrong_password_or_confirmation(self):
        self.assertEqual(self.delete(password='nope').status_code, 400)
        self.assertEqual(self.delete(confirm='yes').status_code, 400)
        self.assertTrue(User.objects.get(pk=self.renter.pk).is_active)

    def test_delete_anonymizes_and_keeps_booking_and_payment_records(self):
        booking = _booking(self.renter, self.car)
        payment = Payment.objects.create(booking=booking, customer=self.renter, organization=self.org,
                                         amount=Decimal('400'), currency='USD', status=Payment.Status.SUCCEEDED,
                                         payout_status=Payment.PayoutStatus.PAID)
        licence = DriverLicense.objects.create(
            user=self.renter, legal_name='Rita Renter', license_number='D123', issuing_country='US',
            issuing_region='ID', expiry_date=timezone.now().date() + timedelta(days=900),
            date_of_birth='1990-01-01')
        licence.front_image.save('front.jpg', ContentFile(JPEG))
        licence_path = licence.front_image.path
        conv = Conversation.objects.create(booking=booking)
        conv.participants.add(self.renter, self.owner)
        Message.objects.create(conversation=conv, sender=self.renter, body='My phone is 555 123 4567')
        Message.objects.create(conversation=conv, sender=self.owner, body='Thanks!')
        Favorite.objects.create(user=self.renter, vehicle=self.car)
        SavedSearch.objects.create(user=self.renter, kind=SavedSearch.Kind.values[0], name='Boise', params={'city': 'Boise'})

        with self.captureOnCommitCallbacks(execute=True):
            response = self.delete()
        self.assertEqual(response.status_code, 200, response.data)

        user = User.objects.get(pk=self.renter.pk)
        self.assertFalse(user.is_active)
        self.assertIsNotNone(user.deleted_at)
        self.assertNotIn('renter', user.email)
        self.assertTrue(user.email.endswith('@deleted.invalid'))
        self.assertEqual((user.first_name, user.last_name, user.phone_number), ('', '', ''))
        self.assertFalse(user.has_usable_password())
        # Records we must keep.
        self.assertTrue(Booking.objects.filter(pk=booking.pk, user=user).exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk).exists())
        # Personal data and documents gone.
        self.assertFalse(DriverLicense.objects.filter(user=user).exists())
        import os

        self.assertFalse(os.path.exists(licence_path))
        self.assertFalse(Favorite.objects.filter(user=user).exists())
        self.assertFalse(SavedSearch.objects.filter(user=user).exists())
        mine = Message.objects.get(conversation=conv, sender=user)
        self.assertNotIn('555', mine.body)
        self.assertEqual(Message.objects.get(conversation=conv, sender=self.owner).body, 'Thanks!')
        # Signed out everywhere, cannot sign in again, email can be reused for a new account.
        self.assertEqual(APIClient().post('/api/auth/login/', {'email': 'renter@test.com', 'password': 'Pass@12345'},
                                          format='json').status_code, 401)
        signup = APIClient().post('/api/auth/register/', {
            'email': 'renter@test.com', 'password': 'Collector@1977', 'country': 'US', 'accept_terms': True,
        }, format='json')
        self.assertEqual(signup.status_code, 201)

    def test_delete_signs_out_bearer_sessions_and_clears_cookies(self):
        mobile = APIClient()
        tokens = mobile.post('/api/token/', {'email': 'renter@test.com', 'password': 'Pass@12345'}, format='json').data
        mobile.credentials(HTTP_AUTHORIZATION=f'Bearer {tokens["access"]}')
        response = self.delete(client=mobile)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mobile.get('/api/auth/me/').status_code, 401)

    def test_owner_deletion_unlists_cars_withdraws_listings_and_removes_documents(self):
        kyc = KYCProfile.objects.create(user=self.owner, document_type='drivers_license', document_number='D99',
                                        legal_name='Sam Owner')
        kyc.id_document.save('id.jpg', ContentFile(JPEG))
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1977, make='Pontiac',
                                             model='Firebird', asking_price=Decimal('38000'), country='US',
                                             status=SaleListing.Status.ACTIVE)
        self.car.address_line = '12 Private Lane'
        self.car.save()
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.delete().status_code, 200)
        self.car.refresh_from_db()
        listing.refresh_from_db()
        self.assertFalse(self.car.is_active)
        self.assertEqual(self.car.address_line, '')
        self.assertEqual(listing.status, SaleListing.Status.WITHDRAWN)
        self.assertFalse(KYCProfile.objects.filter(user=self.owner).exists())

    def test_open_offers_are_withdrawn(self):
        other_owner, other_org, _ = owner_with_car()
        listing = SaleListing.objects.create(organization=other_org, created_by=other_owner, year=1970, make='Ford',
                                             model='Bronco', asking_price=Decimal('30000'), country='US',
                                             status=SaleListing.Status.ACTIVE)
        offer = Offer.objects.create(listing=listing, buyer=self.renter, amount=Decimal('28000'),
                                     expires_at=timezone.now() + timedelta(days=2))
        self.assertEqual(self.delete().status_code, 200)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.Status.WITHDRAWN)

    def test_rate_limited(self):
        codes = [self.delete(password='bad').status_code for _ in range(12)]
        self.assertIn(429, codes)


class ExportTests(DeletionBase):
    def test_export_contains_my_data_only(self):
        booking = _booking(self.renter, self.car)
        other = make_user('someone@test.com')
        _booking(other, self.car)
        conv = Conversation.objects.create(booking=booking)
        conv.participants.add(self.renter, self.owner)
        Message.objects.create(conversation=conv, sender=self.renter, body='Hello from Rita')
        response = self.client.get('/api/account/export/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        data = json.loads(b''.join(response.streaming_content) if response.streaming else response.content)
        self.assertEqual(data['profile']['email'], 'renter@test.com')
        self.assertEqual(data['profile']['phone_number'], '5551234567')
        self.assertEqual(len(data['bookings_as_renter']), 1)
        self.assertEqual(data['messages_sent'][0]['body'], 'Hello from Rita')
        self.assertNotIn('someone@test.com', json.dumps(data))
        self.assertNotIn('password', json.dumps(data['profile']))

    def test_export_requires_sign_in_and_is_rate_limited(self):
        self.assertEqual(APIClient().get('/api/account/export/').status_code, 401)
        codes = [self.client.get('/api/account/export/').status_code for _ in range(7)]
        self.assertIn(429, codes)
