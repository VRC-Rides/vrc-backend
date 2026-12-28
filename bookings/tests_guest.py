"""Guest booking and the private trip link."""


from datetime import date, timedelta

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from bookings.guest import find_link, hash_token, issue_link
from bookings.models import Booking, GuestTripLink

from users.models import DriverLicense
from vrcrides.environment import check_environment
from vrcrides.testing import StripeMixin, _real_png, days_from_now, make_user, owner_with_car


def png(name='front.png'):
    return SimpleUploadedFile(name, _real_png(), content_type='image/png')


@override_settings(QA_TOOLS=False)  # the live site unless a test says QA
class GuestBase(StripeMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.owner, self.org, self.car = owner_with_car(drive_mode='self_drive', instant=True)
        self.client = APIClient()

    def form(self, car=None, email='guest@example.com', **extra):
        data = {'vehicle': (car or self.car).id, 'start_at': days_from_now(5).isoformat(),
                'end_at': days_from_now(7).isoformat(), 'first_name': 'Gia', 'last_name': 'Guest', 'email': email,
                'phone': '+1 208 555 0100', 'accept_terms': 'true', 'message': 'Hi!'}
        if (car or self.car).drive_mode == 'self_drive':
            data.update({'license_number': 'G1234567', 'issuing_country': 'US', 'issuing_region': 'ID',
                         'expiry_date': date(timezone.now().year + 4, 1, 1).isoformat(),
                         'date_of_birth': '1985-05-05', 'front_image': png(), 'back_image': png('back.png')})
        data.update(extra)
        return data

    def book(self, **kw):
        return self.client.post('/api/guest/bookings/', self.form(**kw), format='multipart')

    def trip(self, token):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Trip {token}')
        return c


class CheckoutTests(GuestBase):
    def test_price_and_needs_without_an_account(self):
        r = self.client.get('/api/checkout/', {'vehicle': self.car.id, 'start_at': days_from_now(5).isoformat(),
                                               'end_at': days_from_now(7).isoformat()})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.data['available'])
        self.assertTrue(r.data['needs']['license'])
        self.assertFalse(r.data['needs']['insurance'])  # the owner's policy covers these dates
        self.assertIn('We hold $', r.data['hold_text'])
        self.assertFalse(r.data['qa_tools'])

    def test_insurance_needed_only_when_owner_policy_does_not_cover(self):
        _, _, car = owner_with_car(insured=False)
        r = self.client.get('/api/checkout/', {'vehicle': car.id, 'start_at': days_from_now(5).isoformat(),
                                               'end_at': days_from_now(7).isoformat()})
        self.assertTrue(r.data['needs']['insurance'])
        self.assertFalse(r.data['needs']['license'])  # chauffeur car

    def test_logged_in_renter_skips_what_we_have(self):
        user = make_user(phone_number='+12085550000')
        DriverLicense.objects.create(user=user, legal_name='A', license_number='X1', issuing_country='US',
                                     issuing_region='ID', expiry_date=date(2031, 1, 1), date_of_birth=date(1980, 1, 1))
        self.client.force_authenticate(user)
        r = self.client.get('/api/checkout/', {'vehicle': self.car.id, 'start_at': days_from_now(5).isoformat(),
                                               'end_at': days_from_now(7).isoformat()})
        self.assertEqual(r.data['needs'], {'license': False, 'insurance': False, 'phone': False, 'name': False})


class GuestBookingTests(GuestBase):
    def test_guest_books_with_license_and_gets_a_trip_token(self):
        r = self.book()
        self.assertEqual(r.status_code, 201, r.data)
        booking = Booking.objects.get(pk=r.data['booking']['id'])
        self.assertTrue(booking.user.is_guest)
        self.assertEqual(booking.user.guest_email, 'guest@example.com')
        self.assertFalse(booking.user.has_usable_password())
        self.assertEqual(DriverLicense.objects.get(user=booking.user).status, 'pending')
        self.assertNotIn('trip_link', r.data)  # live site: the link goes by email only
        link = find_link(r.data['trip_token'])
        self.assertFalse(link.proven)
        self.assertEqual(link.token_hash, hash_token(r.data['trip_token']))
        self.assertFalse(GuestTripLink.objects.filter(token_hash=r.data['trip_token']).exists())

    def test_guest_pays_with_the_trip_link_and_card_is_held(self):
        r = self.book()
        guest = self.trip(r.data['trip_token'])
        pay = guest.post('/api/payments/', {'booking_id': r.data['booking']['id']}, format='json')
        self.assertEqual(pay.status_code, 201, pay.data)
        self.assertEqual(self.stripe.calls[-1][1]['capture_method'], 'manual')

    def test_terms_required(self):
        self.assertEqual(self.book(accept_terms='false').status_code, 400)

    def test_too_young_refused_before_anything_is_created(self):
        r = self.book(date_of_birth=f'{timezone.now().year - 20}-01-01')
        self.assertEqual(r.status_code, 400)
        self.assertIn('at least 25', str(r.data))
        self.assertFalse(Booking.objects.exists())

    def test_existing_account_email_is_never_touched_or_revealed(self):
        member = make_user('taken@example.com')
        before = (member.email, member.password, member.first_name)
        r = self.book(email='taken@example.com')
        self.assertEqual(r.status_code, 201)
        member.refresh_from_db()
        self.assertEqual((member.email, member.password, member.first_name), before)
        self.assertNotIn('account', str(r.data).lower().replace('payment', ''))
        self.assertFalse(Booking.objects.filter(user=member).exists())

    def test_dates_already_taken(self):
        self.assertEqual(self.book().status_code, 201)
        r = self.book(email='second@example.com')
        self.assertEqual(r.status_code, 400)

    def test_rate_limited_per_email(self):
        from unittest.mock import patch

        from bookings.guest_views import GuestEmailThrottle

        cars = [owner_with_car(drive_mode='self_drive')[2] for _ in range(3)]
        rates = {**GuestEmailThrottle.THROTTLE_RATES, 'guest_booking_email': '2/hour'}
        with patch.object(GuestEmailThrottle, 'THROTTLE_RATES', rates):
            codes = [self.book(car=c).status_code for c in cars]
        self.assertEqual(codes[:2], [201, 201])
        self.assertEqual(codes[2], 429)


class TripLinkTests(GuestBase):
    def setUp(self):
        super().setUp()
        r = self.book()
        self.token = r.data['trip_token']
        self.booking = Booking.objects.get(pk=r.data['booking']['id'])

    def test_trip_link_opens_its_trip(self):
        r = self.trip(self.token).get('/api/guest/trip/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['booking']['id'], self.booking.id)
        self.assertEqual(r.data['email_hint'], 'g***@example.com')

    def test_another_guests_trip_cannot_be_opened(self):
        _, _, car2 = owner_with_car(drive_mode='self_drive')
        other = self.book(car=car2, email='other@example.com')
        mine = self.trip(self.token)
        self.assertEqual(mine.get(f"/api/bookings/{other.data['booking']['id']}/").status_code, 401)
        self.assertIn(mine.get(f"/api/payments/?booking={other.data['booking']['id']}").status_code, (401, 403))
        theirs = self.trip(other.data['trip_token']).get('/api/guest/trip/')
        self.assertEqual(theirs.data['booking']['id'], other.data['booking']['id'])

    def test_link_does_not_open_account_features(self):
        c = self.trip(self.token)
        for method, path in [('get', '/api/auth/me/'), ('get', '/api/bookings/'), ('get', '/api/favorites/'),
                             ('post', '/api/vehicles/'), ('post', '/api/offers/'), ('post', '/api/sale-listings/'),
                             ('get', '/api/users/me/'), ('post', '/api/bookings/')]:
            self.assertIn(getattr(c, method)(path, {}, format='json').status_code, (401, 403), path)

    def test_guessed_expired_and_replaced_links_fail(self):
        self.assertEqual(self.trip('x' * 43).get('/api/guest/trip/').status_code, 401)
        new = self.trip(self.token).post('/api/guest/trip/replace/').data['trip_token']
        self.assertEqual(self.trip(self.token).get('/api/guest/trip/').status_code, 401)
        self.assertEqual(self.trip(new).get('/api/guest/trip/').status_code, 200)
        GuestTripLink.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.trip(new).get('/api/guest/trip/').status_code, 401)

    def test_link_expires_after_the_trip(self):
        token = issue_link(self.booking, proven=True)
        link = find_link(token)
        self.assertEqual(link.expires_at.date(), (self.booking.end_at + timedelta(days=30)).date())

    def test_guest_cancels_through_link(self):
        r = self.trip(self.token).post(f'/api/bookings/{self.booking.id}/cancel/', {}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)

    def test_guest_messages_the_owner(self):
        c = self.trip(self.token)
        r = c.post('/api/conversations/', {'booking': self.booking.id, 'body': 'What time?'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)

    def test_unproven_link_cannot_add_password(self):
        r = self.trip(self.token).post('/api/guest/trip/keep/', {'password': 'Str0ng-pass-99'}, format='json')
        self.assertEqual(r.data['status'], 'email_sent')
        self.booking.user.refresh_from_db()
        self.assertTrue(self.booking.user.is_guest)

    def test_proven_link_adds_password_and_keeps_trip(self):
        proven = issue_link(self.booking, proven=True)
        r = self.trip(proven).post('/api/guest/trip/keep/', {'password': 'Str0ng-pass-99'}, format='json')
        self.assertEqual(r.data['status'], 'account_created', r.data)
        user = self.booking.user
        user.refresh_from_db()
        self.assertFalse(user.is_guest)
        self.assertEqual(user.email, 'guest@example.com')
        self.assertTrue(user.check_password('Str0ng-pass-99'))
        self.assertEqual(self.trip(proven).get('/api/guest/trip/').status_code, 401)  # links retired

    def test_email_with_account_is_not_revealed_by_keep(self):
        member = make_user('guest@example.com')
        proven = issue_link(self.booking, proven=True)
        r = self.trip(proven).post('/api/guest/trip/keep/', {'password': 'Str0ng-pass-99'}, format='json')
        self.assertEqual(r.data, {'status': 'email_sent'})
        member.refresh_from_db()
        self.assertTrue(member.check_password('Pass@12345'))

    def test_owner_of_email_claims_trip_after_login(self):
        member = make_user('guest@example.com')
        proven = issue_link(self.booking, proven=True)
        c = APIClient()
        c.force_authenticate(member)
        r = c.post('/api/guest/trip/claim/', {}, format='json', HTTP_X_TRIP_TOKEN=proven)
        self.assertEqual(r.status_code, 200, r.data)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.user, member)

    def test_claim_refused_for_other_email_or_unproven_link(self):
        stranger = make_user('stranger@example.com')
        c = APIClient()
        c.force_authenticate(stranger)
        proven = issue_link(self.booking, proven=True)
        self.assertEqual(c.post('/api/guest/trip/claim/', {}, HTTP_X_TRIP_TOKEN=proven).status_code, 400)
        member = make_user('guest@example.com')
        c.force_authenticate(member)
        self.assertEqual(c.post('/api/guest/trip/claim/', {}, HTTP_X_TRIP_TOKEN=self.token).status_code, 400)

    def test_lost_link_reply_is_always_the_same(self):
        a = self.client.post('/api/guest/trip/lost/', {'email': 'guest@example.com'}, format='json').data
        b = self.client.post('/api/guest/trip/lost/', {'email': 'nobody@example.com'}, format='json').data
        self.assertEqual(a, b)

    def test_guest_emails_go_to_real_address_with_trip_link(self):
        from notifications.models import NotificationTask

        task = NotificationTask.objects.filter(user=self.booking.user).first()
        self.assertEqual(task.payload['to'], 'guest@example.com')
        self.assertNotIn('trip', str(task.payload['context']))  # no token stored in the row
        from django.core import mail

        from notifications.tasks import deliver_notification

        deliver_notification(task.id)
        self.assertIn('/trip/', mail.outbox[-1].body)
        self.assertNotIn('/dashboard', mail.outbox[-1].body)

    def test_guest_cannot_log_in(self):
        r = APIClient().post('/api/auth/login/', {'email': self.booking.user.email, 'password': ''}, format='json')
        self.assertNotEqual(r.status_code, 200)


@override_settings(QA_TOOLS=True, ENVIRONMENT='staging')
class QaToolsTests(GuestBase):
    def test_sample_documents_and_on_screen_link(self):
        form = self.form(use_sample_documents='true')
        for k in ('license_number', 'front_image', 'back_image', 'date_of_birth', 'expiry_date'):
            form.pop(k)
        r = self.client.post('/api/guest/bookings/', form, format='multipart')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertTrue(r.data['trip_link'].startswith('/trip/'))
        booking = Booking.objects.get(pk=r.data['booking']['id'])
        self.assertEqual(DriverLicense.objects.get(user=booking.user).status, 'approved')
        self.assertTrue(find_link(r.data['trip_link'].split('/')[-1]).proven)


class QaToolsOffTests(GuestBase):
    def test_sample_documents_refused_on_live(self):
        r = self.book(use_sample_documents='true')
        self.assertEqual(r.status_code, 400)
        user = make_user()
        c = APIClient()
        c.force_authenticate(user)
        self.assertEqual(c.post('/api/licenses/sample/').status_code, 404)

    def test_qa_tools_cannot_be_switched_on_for_the_live_site(self):
        for env in ('production', 'prod', 'live', ''):
            with self.assertRaises(ImproperlyConfigured, msg=env):
                check_environment(environment=env, stripe_secret_key='', stripe_publishable_key='', debug=False,
                                  qa_tools=True)
        check_environment(environment='staging', stripe_secret_key='', stripe_publishable_key='', debug=False,
                          qa_tools=True)

    def test_test_pay_is_404_on_live(self):
        r = self.book()
        guest = self.trip(r.data['trip_token'])
        pay = guest.post('/api/payments/', {'booking_id': r.data['booking']['id']}, format='json')
        self.assertEqual(guest.post(f"/api/payments/{pay.data['id']}/test_pay/", {'outcome': 'success'},
                                    format='json').status_code, 404)





@override_settings(QA_TOOLS=True, ENVIRONMENT='staging')
class QaTestPaymentTests(TestCase):
    """The QA "Test payment, no real money" step, end to end with the real (test) gateway, no Stripe."""

    def setUp(self):
        import os

        cache.clear()
        self._key = os.environ.pop('STRIPE_SECRET_KEY', None)
        self.owner, self.org, self.car = owner_with_car(drive_mode='self_drive', instant=True)

    def tearDown(self):
        import os

        if self._key is not None:
            os.environ['STRIPE_SECRET_KEY'] = self._key

    def guest_booking(self, car):
        r = APIClient().post('/api/guest/bookings/', {
            'vehicle': car.id, 'start_at': days_from_now(5).isoformat(), 'end_at': days_from_now(7).isoformat(),
            'first_name': 'Gia', 'last_name': 'Guest', 'email': 'gia@example.com', 'phone': '2085550100',
            'accept_terms': 'true', 'use_sample_documents': 'true'}, format='multipart')
        self.assertEqual(r.status_code, 201, r.data)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Trip {r.data['trip_token']}")
        return r.data['booking']['id'], c

    def test_instant_car_test_payment_confirms(self):
        booking_id, c = self.guest_booking(self.car)
        pay = c.post('/api/payments/', {'booking_id': booking_id}, format='json')
        self.assertEqual(pay.status_code, 201, pay.data)
        self.assertTrue(pay.data['provider_data']['test_mode'])
        r = c.post(f"/api/payments/{pay.data['id']}/test_pay/", {'outcome': 'success'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(Booking.objects.get(pk=booking_id).status, Booking.Status.CONFIRMED)

    def test_decline_then_success(self):
        booking_id, c = self.guest_booking(self.car)
        pay = c.post('/api/payments/', {'booking_id': booking_id}, format='json')
        r = c.post(f"/api/payments/{pay.data['id']}/test_pay/", {'outcome': 'decline'}, format='json')
        self.assertEqual(r.data['status'], 'failed')
        again = c.post('/api/payments/', {'booking_id': booking_id}, format='json')
        self.assertEqual(again.data['id'], pay.data['id'])
        c.post(f"/api/payments/{pay.data['id']}/test_pay/", {'outcome': 'success'}, format='json')
        self.assertEqual(Booking.objects.get(pk=booking_id).status, Booking.Status.CONFIRMED)

    def test_owner_approval_car_is_held_until_owner_accepts(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=False)
        booking_id, c = self.guest_booking(car)
        pay = c.post('/api/payments/', {'booking_id': booking_id}, format='json')
        c.post(f"/api/payments/{pay.data['id']}/test_pay/", {'outcome': 'success'}, format='json')
        self.assertEqual(Booking.objects.get(pk=booking_id).status, Booking.Status.HELD)
        owner = APIClient()
        owner.force_authenticate(car.organization.owner)
        owner.post(f'/api/bookings/{booking_id}/accept/')
        self.assertEqual(Booking.objects.get(pk=booking_id).status, Booking.Status.CONFIRMED)


class GuestReviewFixTests(GuestBase):
    def setUp(self):
        super().setUp()
        r = self.book()
        self.token = r.data['trip_token']
        self.booking = Booking.objects.get(pk=r.data['booking']['id'])

    def test_claim_moves_the_conversation_too(self):
        c = self.trip(self.token)
        conv = c.post('/api/conversations/', {'booking': self.booking.id, 'body': 'Hi'}, format='json').data['id']
        member = make_user('guest@example.com')
        proven = issue_link(self.booking, proven=True)
        account = APIClient()
        account.force_authenticate(member)
        account.post('/api/guest/trip/claim/', {}, format='json', HTTP_X_TRIP_TOKEN=proven)
        self.assertEqual(account.get(f'/api/conversations/{conv}/').status_code, 200)

    def test_replace_and_keep_are_rate_limited(self):
        from unittest.mock import patch

        from rest_framework.throttling import ScopedRateThrottle

        rates = {**ScopedRateThrottle.THROTTLE_RATES, 'guest_link': '2/hour'}
        with patch.object(ScopedRateThrottle, 'THROTTLE_RATES', rates):
            codes = [self.trip(self.token).post('/api/guest/trip/keep/', {}, format='json').status_code
                     for _ in range(3)]
        self.assertEqual(codes[-1], 429)
