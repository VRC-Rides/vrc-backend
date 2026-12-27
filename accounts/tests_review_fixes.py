"""Fixes from the independent review of accounts, files and staging (each failed before its fix)."""

import io
import os
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import boto3
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from moto import mock_aws
from PIL import Image
from rest_framework.test import APIClient, APITestCase

from accounts.deletion import deletion_blockers
from accounts.models import User
from bookings.models import Booking
from marketplace.models import Offer, SaleListing, SaleListingImage
from payments.models import Deposit
from vrcrides.testing import days_from_now, make_user, owner_with_car


class ForgotPasswordTimingTests(APITestCase):
    def test_known_and_unknown_emails_take_the_same_path(self):
        """The request only enqueues one task with the address; the lookup happens in the task."""
        make_user('known@test.com')
        with patch('accounts.password_views.send_password_reset_for.delay') as task:
            APIClient().post('/api/auth/password/forgot/', {'email': 'known@test.com'}, format='json')
            APIClient().post('/api/auth/password/forgot/', {'email': 'nobody@test.com'}, format='json')
        self.assertEqual([c.args for c in task.call_args_list], [('known@test.com',), ('nobody@test.com',)])


class ProxyTests(TestCase):
    def test_number_of_trusted_proxies_comes_from_the_environment(self):
        from django.conf import settings

        self.assertIn('NUM_PROXIES', settings.REST_FRAMEWORK)


class MoreGateTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car()
        User.objects.filter(pk=self.owner.pk).update(email_verified_at=None)
        self.owner.refresh_from_db()

    def test_publishing_a_sale_listing_needs_verified_email(self):
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1977, make='Ford',
                                             model='Bronco', asking_price=Decimal('30000'), country='US', state='ID',
                                             city='Boise', vin='1G2FS87K7LN123456')
        SaleListingImage.objects.create(listing=listing, image='sale-listings/x/a.jpg', position=1)
        self.client.force_authenticate(self.owner)
        response = self.client.post(reverse('sale-listing-publish', args=[listing.id]))
        self.assertEqual(response.status_code, 403)

    def test_relisting_a_car_needs_verified_email(self):
        # A car that was live once and is now paused (a never-published draft uses Publish instead).
        self.car.is_active = False
        self.car.published_at = timezone.now()
        self.car.save()
        self.client.force_authenticate(self.owner)
        response = self.client.patch(f'/api/vehicles/{self.car.id}/', {'is_active': True}, format='json')
        self.assertEqual(response.status_code, 403)
        # Other edits (and pausing) stay possible.
        self.assertEqual(self.client.patch(f'/api/vehicles/{self.car.id}/', {'description': 'x'},
                                           format='json').status_code, 200)

    def test_counter_offer_needs_verified_email(self):
        buyer = make_user()
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1977, make='Ford',
                                             model='Bronco', asking_price=Decimal('30000'), country='US',
                                             status=SaleListing.Status.ACTIVE, negotiable=True)
        offer = Offer.objects.create(listing=listing, buyer=buyer, amount=Decimal('25000'),
                                     expires_at=timezone.now() + timedelta(days=2))
        self.client.force_authenticate(self.owner)
        response = self.client.post(reverse('offer-counter', args=[offer.id]), {'amount': '28000'})
        self.assertEqual(response.status_code, 403)


class DeletionReviewTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car()
        self.renter = make_user()

    def _booking(self, status, days=5):
        start = days_from_now(days)
        return Booking.objects.create(user=self.renter, vehicle=self.car, start_at=start,
                                      end_at=start + timedelta(days=1), status=status,
                                      total_amount=Decimal('100'), currency='USD')

    def test_legacy_created_booking_blocks(self):
        self._booking(Booking.Status.CREATED)
        self.assertEqual([b['code'] for b in deletion_blockers(self.renter)], ['open_trips'])

    def test_held_deposit_blocks(self):
        booking = self._booking(Booking.Status.COMPLETED, days=-3)
        Deposit.objects.create(user=self.renter, booking=booking, amount=Decimal('500'), currency='USD',
                               status=Deposit.Status.AUTHORIZED)
        self.assertEqual([b['code'] for b in deletion_blockers(self.renter)], ['open_trips'])

    def test_offer_and_booking_texts_and_admin_flags_are_cleared(self):
        other_owner, other_org, _ = owner_with_car()
        listing = SaleListing.objects.create(organization=other_org, created_by=other_owner, year=1970,
                                             make='Ford', model='Bronco', asking_price=Decimal('30000'),
                                             country='US', status=SaleListing.Status.ACTIVE)
        offer = Offer.objects.create(listing=listing, buyer=self.renter, amount=Decimal('1'),
                                     message='Call me on 555 0100', status=Offer.Status.DECLINED,
                                     expires_at=timezone.now())
        booking = self._booking(Booking.Status.COMPLETED, days=-10)
        Booking.objects.filter(pk=booking.pk).update(renter_message='I live at 1 Elm St')
        User.objects.filter(pk=self.renter.pk).update(is_superuser=True)
        self.client.force_authenticate(self.renter)
        response = self.client.post('/api/account/delete/', {'password': 'Pass@12345', 'confirm': 'DELETE'},
                                    format='json')
        self.assertEqual(response.status_code, 200, response.data)
        offer.refresh_from_db()
        booking.refresh_from_db()
        user = User.objects.get(pk=self.renter.pk)
        self.assertEqual(offer.message, '')
        self.assertEqual(booking.renter_message, '')
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.role, User.Role.MEMBER)


@override_settings(ENVIRONMENT='staging', STAGING_ACCESS_KEY='k')
class StagingAdminTests(TestCase):
    def test_admin_login_page_is_reachable_in_a_browser(self):
        self.assertEqual(APIClient().get('/admin/login/').status_code, 200)


@mock_aws
class MoveCleansPublicPhotosTests(TestCase):
    def test_old_car_photos_lose_gps_when_moved(self):
        from vrcrides.tests_storage import S3_SETTINGS, _s3_storages, jpeg_with_gps

        os.environ.setdefault('AWS_ACCESS_KEY_ID', 'testing')
        os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'testing')
        s3 = boto3.client('s3', region_name='us-east-1')
        s3.create_bucket(Bucket='vrc-public-test')
        s3.create_bucket(Bucket='vrc-private-test')
        media, private = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        self.addCleanup(shutil.rmtree, private, True)
        os.makedirs(os.path.join(media, 'vehicles', '1'))
        with open(os.path.join(media, 'vehicles', '1', 'a.jpg'), 'wb') as f:
            f.write(jpeg_with_gps(size=(300, 200)))
        with override_settings(STORAGES=_s3_storages(), MEDIA_ROOT=media, PRIVATE_MEDIA_ROOT=private, **S3_SETTINGS):
            call_command('move_files_to_storage', stdout=io.StringIO())
        data = s3.get_object(Bucket='vrc-public-test', Key='vehicles/1/a.jpg')['Body'].read()
        self.assertEqual(len(Image.open(io.BytesIO(data)).getexif()), 0)
