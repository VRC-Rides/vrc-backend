"""Admin two-step login, and QA accounts that the live site refuses."""

import os
from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts import mfa
from accounts.models import User
from vrcrides.environment import check_environment

KEY = Fernet.generate_key().decode()
PW = 'Correct-Horse-9!'


def _env(**kw):
    base = dict(environment='production', stripe_secret_key='', stripe_publishable_key='', debug=False)
    base.update(kw)
    return check_environment(**base)


class LiveSiteNeedsMfaTests(TestCase):
    def test_production_refuses_to_start_without_admin_mfa(self):
        with self.assertRaises(ImproperlyConfigured):
            _env()
        with self.assertRaises(ImproperlyConfigured):
            _env(admin_mfa_required=True)  # no keys
        with self.assertRaises(ImproperlyConfigured):
            _env(environment='prod', admin_mfa_required=False)  # a mistyped name counts as live
        _env(admin_mfa_required=True, mfa_data_keys=KEY)

    def test_production_refuses_the_qa_email_allow_list(self):
        with self.assertRaises(ImproperlyConfigured):
            _env(admin_mfa_required=True, mfa_data_keys=KEY, qa_email_allow='a@example.com')

    def test_qa_site_and_development_may_run_without_mfa(self):
        _env(environment='staging')
        _env(environment='development')


@override_settings(ADMIN_MFA_REQUIRED=True, MFA_DATA_KEYS=KEY)
class AdminMfaLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(email='boss@example.com', password=PW, is_staff=True,
                                              role=User.Role.ADMIN)
        self.member = User.objects.create_user(email='member@example.com', password=PW)
        self.secret = mfa.generate_secret()
        User.objects.filter(pk=self.admin.pk).update(mfa_secret=mfa.encrypt(self.secret))
        self.client = APIClient()

    def test_admin_without_code_is_asked_for_one(self):
        for url in ('/api/auth/login/', '/api/token/'):
            r = self.client.post(url, {'email': 'boss@example.com', 'password': PW}, format='json')
            self.assertEqual(r.status_code, 401, url)
            self.assertTrue(r.json()['mfa_required'], url)

    def test_admin_with_a_valid_code_signs_in_and_the_code_cannot_be_reused(self):
        code = mfa.code_at(self.secret, mfa.current_step())
        r = self.client.post('/api/token/', {'email': 'boss@example.com', 'password': PW, 'otp': code},
                             format='json')
        self.assertEqual(r.status_code, 200)
        r = self.client.post('/api/token/', {'email': 'boss@example.com', 'password': PW, 'otp': code},
                             format='json')
        self.assertEqual(r.status_code, 401)

    def test_wrong_code_or_wrong_password_fails(self):
        r = self.client.post('/api/auth/login/', {'email': 'boss@example.com', 'password': PW, 'otp': '000000'},
                             format='json')
        self.assertEqual(r.status_code, 401)
        r = self.client.post('/api/auth/login/', {'email': 'boss@example.com', 'password': 'nope-nope-1'},
                             format='json')
        self.assertEqual(r.status_code, 401)
        self.assertNotIn('mfa_required', r.json())

    def test_admin_not_enrolled_cannot_sign_in(self):
        User.objects.filter(pk=self.admin.pk).update(mfa_secret='')
        r = self.client.post('/api/auth/login/', {'email': 'boss@example.com', 'password': PW, 'otp': '123456'},
                             format='json')
        self.assertEqual(r.status_code, 401)
        self.assertIn('not set up', r.json()['detail'])

    def test_members_need_no_code(self):
        r = self.client.post('/api/auth/login/', {'email': 'member@example.com', 'password': PW}, format='json')
        self.assertEqual(r.status_code, 200)

    def test_wrong_codes_lock_the_code_step_even_for_a_valid_code(self):
        for _ in range(mfa.MAX_FAILED_CODES):
            self.client.post('/admin/login/', {'username': 'boss@example.com', 'password': PW, 'otp': '000000'})
        code = mfa.code_at(self.secret, mfa.current_step())
        r = self.client.post('/api/token/', {'email': 'boss@example.com', 'password': PW, 'otp': code},
                             format='json')
        self.assertEqual(r.status_code, 401)
        self.assertTrue(r.json()['mfa_required'])
        r = self.client.post('/api/auth/login/', {'email': 'member@example.com', 'password': PW}, format='json')
        self.assertEqual(r.status_code, 200)

    def test_asking_for_the_code_does_not_count_as_a_wrong_code(self):
        for _ in range(mfa.MAX_FAILED_CODES + 2):
            self.client.post('/api/auth/login/', {'email': 'boss@example.com', 'password': PW}, format='json')
        code = mfa.code_at(self.secret, mfa.current_step())
        r = self.client.post('/api/token/', {'email': 'boss@example.com', 'password': PW, 'otp': code},
                             format='json')
        self.assertEqual(r.status_code, 200)

    def test_the_same_code_sent_twice_at_once_is_accepted_only_once(self):
        first = User.objects.get(pk=self.admin.pk)
        second = User.objects.get(pk=self.admin.pk)  # loaded before either login records the step
        code = mfa.code_at(self.secret, mfa.current_step())
        self.assertTrue(mfa.check_code(first, code))
        self.assertFalse(mfa.check_code(second, code))

    def test_django_admin_login_needs_the_code_too(self):
        r = self.client.post('/admin/login/', {'username': 'boss@example.com', 'password': PW})
        self.assertNotEqual(r.status_code, 302)  # stays on the login page


class QaAccountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.qa = User.objects.create_user(email='qa-owner@example.com', password=PW, is_qa_account=True)

    @override_settings(ENVIRONMENT='production', ADMIN_MFA_REQUIRED=True, MFA_DATA_KEYS=KEY)
    def test_live_site_refuses_qa_accounts(self):
        for url in ('/api/auth/login/', '/api/token/'):
            r = APIClient().post(url, {'email': 'qa-owner@example.com', 'password': PW}, format='json')
            self.assertEqual(r.status_code, 401, url)

    @override_settings(ENVIRONMENT='staging')
    def test_qa_site_accepts_them(self):
        r = APIClient().post('/api/auth/login/', {'email': 'qa-owner@example.com', 'password': PW}, format='json')
        self.assertEqual(r.status_code, 200)

    @override_settings(ENVIRONMENT='production')
    def test_seed_refuses_on_the_live_site(self):
        with self.assertRaises(CommandError):
            call_command('seed_qa_accounts', stdout=StringIO())


@override_settings(ENVIRONMENT='development', QA_TOOLS=True, STRIPE_SECRET_KEY='')
class SeedQaAccountsTests(TestCase):
    ENV = {'QA_ADMIN_EMAIL': 'a@qa.example', 'QA_OWNER_EMAIL': 'o@qa.example', 'QA_RENTER_EMAIL': 'r@qa.example',
           'QA_ADMIN_PASSWORD': 'A' * 8 + 'admin-pass-1', 'QA_OWNER_PASSWORD': 'O' * 8 + 'owner-pass-1',
           'QA_RENTER_PASSWORD': 'R' * 8 + 'renter-pass-1'}

    def test_needs_strong_separate_passwords(self):
        env = dict(self.ENV, QA_OWNER_PASSWORD=self.ENV['QA_ADMIN_PASSWORD'])
        with mock.patch.dict(os.environ, env), self.assertRaises(CommandError):
            call_command('seed_qa_accounts', stdout=StringIO())
        env = dict(self.ENV, QA_OWNER_PASSWORD='short')
        with mock.patch.dict(os.environ, env), self.assertRaises(CommandError):
            call_command('seed_qa_accounts', stdout=StringIO())

    def test_no_car_is_listed_twice_and_bookings_of_retired_copies_are_kept(self):
        from assets.models import Vehicle
        from assets.listing import publicly_listed
        from bookings.models import Booking

        self.enterContext(mock.patch.dict(os.environ, {'STRIPE_SECRET_KEY': '', 'ALLOW_DEMO_SEED': 'yes'}))
        call_command('seed_demo_data', stdout=StringIO())
        source = Vehicle.objects.filter(registration_number__startswith='DEMO-', country='US',
                                        daily_rate__isnull=False).order_by('id').first()
        kept = Booking.objects.filter(vehicle=source).count()
        with mock.patch.dict(os.environ, self.ENV):
            call_command('seed_qa_accounts', stdout=StringIO())
        call_command('seed_demo_data', stdout=StringIO())  # seeding the demo cars again keeps them off
        listed = list(publicly_listed(Vehicle.objects.all()).values_list('year', 'make', 'model', 'city'))
        self.assertEqual(len(listed), len(set(listed)), 'the same car is listed twice')
        source.refresh_from_db()
        self.assertFalse(source.is_active)
        self.assertEqual(Booking.objects.filter(vehicle=source).count(), kept)

    def test_makes_the_three_accounts_with_activity_and_prints_no_password(self):
        from bookings.models import Booking
        from marketplace.models import Offer
        from messaging.models import Message
        from notifications.models import NotificationTask

        out = StringIO()
        self.enterContext(mock.patch.dict(os.environ, {'STRIPE_SECRET_KEY': ''}))  # QA test payments (no key)
        with mock.patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', stdout=StringIO())
        with mock.patch.dict(os.environ, self.ENV):
            call_command('seed_qa_accounts', stdout=out)
            call_command('seed_qa_accounts', stdout=out)  # safe to run again
        for value in self.ENV.values():
            if 'pass' in value:
                self.assertNotIn(value, out.getvalue())
        admin = User.objects.get(email='a@qa.example')
        owner = User.objects.get(email='o@qa.example')
        renter = User.objects.get(email='r@qa.example')
        self.assertTrue(admin.is_superuser and admin.is_staff and admin.is_qa_account)
        self.assertTrue(owner.check_password(self.ENV['QA_OWNER_PASSWORD']))
        from assets.models import Vehicle

        self.assertEqual(Vehicle.objects.filter(organization__owner=owner).count(), 3)
        self.assertTrue(Booking.objects.filter(vehicle__organization__owner=owner,
                                               status=Booking.Status.HELD).exists())
        self.assertTrue(Offer.objects.filter(listing__organization__owner=owner, status='pending').exists())
        self.assertTrue(Message.objects.filter(conversation__participants=owner).exists())
        self.assertTrue(Booking.objects.filter(user=renter, status=Booking.Status.COMPLETED).exists())
        self.assertTrue(Booking.objects.filter(user=renter, status__in=[Booking.Status.CONFIRMED,
                                                                       Booking.Status.HELD]).exists())
        self.assertFalse(NotificationTask.objects.filter(user__in=[admin, owner, renter]).exists())
