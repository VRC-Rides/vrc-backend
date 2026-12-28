"""Email verification: sent at sign-up, resend, and required before booking, listing, offers and messaging."""

import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from accounts.models import User
from accounts.tests_passwords import ImmediateEmailMixin
from bookings.models import Booking
from marketplace.models import SaleListing, SaleListingImage
from vrcrides.testing import days_from_now, make_user, owner_with_car

GATED = {'detail': 'Verify your email address to continue.', 'code': 'email_not_verified'}


def _verify_token(message):
    match = re.search(r'/verify-email\?token=([\w:.\-]+)', message.body)
    assert match, message.body
    return match.group(1)


@override_settings(QA_AUTO_VERIFY_EMAIL=True)
class QaAutoVerifyTests(ImmediateEmailMixin, APITestCase):
    """The QA site sends no real emails: new accounts there are confirmed at sign-up."""

    def test_signup_is_confirmed_and_no_link_is_sent(self):
        response = self.client.post('/api/auth/register/', {
            'email': 'qa-new@test.com', 'password': 'Collector@1977', 'country': 'US', 'first_name': 'New',
            'last_name': 'Member', 'accept_terms': True,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['user']['email_verified'])
        self.assertTrue(User.objects.get(email='qa-new@test.com').email_verified)
        self.assertEqual(len(mail.outbox), 0)


class SignupVerificationTests(ImmediateEmailMixin, APITestCase):
    def _register(self, email='new@test.com'):
        return self.client.post('/api/auth/register/', {
            'email': email, 'password': 'Collector@1977', 'country': 'US', 'first_name': 'New',
            'last_name': 'Member', 'accept_terms': True,
        }, format='json')

    def test_signup_is_unverified_and_sends_a_link(self):
        response = self._register()
        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data['user']['email_verified'])
        self.assertIsNone(response.data['user']['email_verification_deadline'])
        self.assertEqual(len(mail.outbox), 1)
        token = _verify_token(mail.outbox[0])
        verify = APIClient().post('/api/auth/email/verify/', {'token': token}, format='json')
        self.assertEqual(verify.status_code, 200, verify.data)
        self.assertTrue(User.objects.get(email='new@test.com').email_verified)
        self.assertTrue(self.client.get('/api/auth/me/').data['email_verified'])

    def test_bad_or_expired_token(self):
        self._register()
        token = _verify_token(mail.outbox[0])
        self.assertEqual(APIClient().post('/api/auth/email/verify/', {'token': token + 'x'}).data['code'],
                         'invalid_link')
        with patch('django.core.signing.time.time', return_value=timezone.now().timestamp() + 4 * 86400):
            expired = APIClient().post('/api/auth/email/verify/', {'token': token}, format='json')
        self.assertEqual(expired.status_code, 400)
        self.assertFalse(User.objects.get(email='new@test.com').email_verified)

    def test_link_for_an_old_address_does_not_verify_a_new_one(self):
        self._register()
        token = _verify_token(mail.outbox[0])
        User.objects.filter(email='new@test.com').update(email='changed@test.com')
        response = APIClient().post('/api/auth/email/verify/', {'token': token}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.get(email='changed@test.com').email_verified)

    def test_resend(self):
        self._register()
        mail.outbox.clear()
        response = self.client.post('/api/auth/email/resend/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        codes = [self.client.post('/api/auth/email/resend/').status_code for _ in range(6)]
        self.assertIn(429, codes)

    def test_resend_when_already_verified(self):
        user = make_user()
        self.client.force_authenticate(user)
        response = self.client.post('/api/auth/email/resend/')
        self.assertTrue(response.data['already_verified'])
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_link_also_verifies_the_address(self):
        self._register()
        self.client.post('/api/auth/password/forgot/', {'email': 'new@test.com'}, format='json')
        match = re.search(r'uid=([\w-]+)&token=([\w-]+)', mail.outbox[-1].body)
        APIClient().post('/api/auth/password/reset/', {'uid': match.group(1), 'token': match.group(2),
                                                       'new_password': 'Another-Pass-2026'}, format='json')
        self.assertTrue(User.objects.get(email='new@test.com').email_verified)


class GateTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car(year=1977, make='Pontiac', model='Firebird')
        self.unverified = make_user(email_verified_at=None)

    def _book(self, user):
        self.client.force_authenticate(user)
        start = days_from_now(5)
        return self.client.post(reverse('booking-list'), {
            'vehicle': self.car.id, 'start_at': start.isoformat(),
            'end_at': (start + timedelta(hours=3)).isoformat(),
        }, format='json')

    def _listing(self):
        listing = SaleListing.objects.create(
            organization=self.org, created_by=self.owner, year=1977, make='Pontiac', model='Firebird',
            asking_price='38000', negotiable=True, vin='1G2FS87K7LN123456', country='US', state='ID', city='Boise',
        )
        SaleListingImage.objects.create(listing=listing, image=f'sale-listings/{listing.id}/a.jpg', position=1)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(reverse('sale-listing-publish', args=[listing.id])).status_code, 200)
        return listing

    def test_booking_needs_verified_email(self):
        response = self._book(self.unverified)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data, GATED)
        self.assertFalse(Booking.objects.exists())

    def test_listing_a_car_needs_verified_email(self):
        self.client.force_authenticate(self.unverified)
        response = self.client.post('/api/vehicles/', {
            'year': 1965, 'make': 'Ford', 'model': 'Mustang', 'state': 'ID', 'city': 'Boise',
            'daily_rate': '150.00', 'registration_number': 'GATE-1',
        }, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'email_not_verified')

    def test_sale_listing_needs_verified_email(self):
        self.client.force_authenticate(self.unverified)
        response = self.client.post(reverse('sale-listing-list'), {
            'year': 1965, 'make': 'Ford', 'model': 'Mustang', 'asking_price': '30000', 'state': 'ID', 'city': 'Boise',
        }, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'email_not_verified')

    def test_offer_needs_verified_email(self):
        listing = self._listing()
        self.client.force_authenticate(self.unverified)
        response = self.client.post(reverse('sale-listing-offers', args=[listing.id]), {'amount': '30000'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'email_not_verified')

    def test_starting_a_conversation_and_sending_messages_need_verified_email(self):
        listing = self._listing()
        self.client.force_authenticate(self.unverified)
        response = self.client.post(reverse('conversation-list'), {'sale_listing': listing.id, 'body': 'Hi'},
                                    format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data['code'], 'email_not_verified')
        # A conversation started while verified (or in grace) cannot be used to send once access lapsed.
        User.objects.filter(pk=self.unverified.pk).update(email_verified_at=timezone.now())
        self.unverified.refresh_from_db()
        conv = self.client.post(reverse('conversation-list'), {'sale_listing': listing.id}, format='json').data
        User.objects.filter(pk=self.unverified.pk).update(email_verified_at=None)
        self.unverified.refresh_from_db()
        self.client.force_authenticate(self.unverified)
        sent = self.client.post(reverse('conversation-messages', args=[conv['id']]), {'body': 'Hello'}, format='json')
        self.assertEqual(sent.status_code, 403)
        # Reading stays open.
        self.assertEqual(self.client.get(reverse('conversation-messages', args=[conv['id']])).status_code, 200)

    def test_existing_account_in_grace_period_keeps_access(self):
        grandfathered = make_user(email_verified_at=None,
                                  email_verification_deadline=timezone.now() + timedelta(days=10))
        self.assertEqual(self._book(grandfathered).status_code, 201)
        self.client.force_authenticate(grandfathered)
        me = self.client.get('/api/auth/me/').data
        self.assertFalse(me['email_verified'])
        self.assertIsNotNone(me['email_verification_deadline'])

    def test_grace_period_ends(self):
        lapsed = make_user(email_verified_at=None, email_verification_deadline=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self._book(lapsed).status_code, 403)

    def test_verified_user_unaffected(self):
        self.assertEqual(self._book(make_user()).status_code, 201)

    def test_unverified_user_can_still_sign_in_and_browse(self):
        client = APIClient()
        login = client.post('/api/auth/login/', {'email': self.unverified.email, 'password': 'Pass@12345'},
                            format='json')
        self.assertEqual(login.status_code, 200)
        self.assertEqual(client.get('/api/vehicles/').status_code, 200)
        self.assertEqual(client.get(reverse('booking-list')).status_code, 200)


class GrandfatherMigrationTests(APITestCase):
    def test_existing_unverified_accounts_get_thirty_days(self):
        from importlib import import_module

        from django.apps import apps

        user = make_user(email_verified_at=None)
        migration = import_module('accounts.migrations.0006_account_security')
        migration.grandfather_existing_accounts(apps, None)
        user.refresh_from_db()
        self.assertAlmostEqual((user.email_verification_deadline - timezone.now()).days, 29, delta=1)
        self.assertTrue(user.may_act_unverified)
