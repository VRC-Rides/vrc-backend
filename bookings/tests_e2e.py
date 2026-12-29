"""
End-to-end journeys through the public API (Phase 6). Stripe is the in-memory
FakeStripe; webhook signature checks are mocked. Each test drives the same
endpoints the web and mobile apps call.

The scenario from the brief: "I own two 1977 cars. With one account I list them
at my own price, rent them out, rent someone else's car, sell one of mine and
make an offer on another."
"""

import re
import shutil
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from bookings.models import Booking
from marketplace.models import SaleListing
from payments.models import OrganizationPaymentSettings, Payment
from payments.tasks import release_due_payouts
from vrcrides.access import personal_organization_for
from vrcrides.testing import StripeMixin, make_car, make_org, make_user, open_documents

D = Decimal
from vrcrides.testing import REAL_PNG as PNG  # noqa: E402


def png(name='photo.png'):
    return SimpleUploadedFile(name, PNG, content_type='image/png')


def pdf(name='doc.pdf'):
    return SimpleUploadedFile(name, b'%PDF-1.4 test', content_type='application/pdf')


class E2EBase(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.mkdtemp(prefix='vrc-e2e-')
        override = override_settings(PRIVATE_MEDIA_ROOT=f'{tmp}/private', MEDIA_ROOT=f'{tmp}/media')
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, tmp, True)
        self.admin = make_user(admin=True)

    # ---- helpers that use the API -------------------------------------------------
    def as_user(self, user):
        self.client.force_authenticate(user)

    def ok(self, response, code=200):
        self.assertEqual(response.status_code, code, getattr(response, 'data', response.content))
        return response.data

    def signup(self, email, country='US'):
        cache.clear()  # the register throttle would otherwise stop the fourth signup in one test
        self.client.force_authenticate(None)
        with self.captureOnCommitCallbacks(execute=True):
            self.ok(self.client.post('/api/auth/register/', {
                'email': email, 'password': 'Collector@1977', 'country': country, 'first_name': 'Sam',
                'last_name': 'Owner', 'accept_terms': True,
            }, format='json'), 201)
        # New accounts confirm their email (link from the sign-up email) before booking or listing.
        link = next(m for m in reversed(mail.outbox) if m.to == [email])
        token = re.search(r'/verify-email\?token=([\w:.\-]+)', link.body).group(1)
        self.ok(self.client.post('/api/auth/email/verify/', {'token': token}, format='json'))
        user = User.objects.get(email=email)
        self.assertTrue(user.email_verified)
        self.assertEqual(user.role, User.Role.MEMBER)
        return user

    def list_car(self, owner, *, make, model, rate, policy='flexible', instant=True, state='ID', city='Boise'):
        self.as_user(owner)
        car = self.ok(self.client.post('/api/vehicles/', {
            'year': 1977, 'make': make, 'model': model, 'state': state, 'city': city,
            'daily_rate': rate, 'cancellation_policy': policy, 'instant_book': instant,
            'drive_mode': 'self_drive', 'registration_number': f'{make[:3].upper()}-77',
            'description': 'Numbers-matching 1977 classic.',
        }, format='json'), 201)
        self.assertEqual(car['era'], 'classic')
        self.ok(self.client.post(f"/api/vehicles/{car['id']}/add_image/", {'image': png()}, format='multipart'), 201)
        today = timezone.now().date()
        self.ok(self.client.post('/api/policies/', {
            'vehicle': car['id'], 'policy_number': f"POL-{car['id']}", 'provider_name': 'Classic Insure',
            'coverage_amount': '250000', 'active_from': str(today - timedelta(days=10)),
            'active_to': str(today + timedelta(days=355)), 'document': pdf(),
        }, format='multipart'), 201)
        return car

    def verify_owner(self, owner):
        """Owner uploads ID and ownership proof; admin approves; Stripe reports payouts ready."""
        self.as_user(owner)
        kyc = self.ok(self.client.post('/api/kyc/', {
            'legal_name': 'Sam Owner', 'document_type': 'drivers_license', 'document_number': 'D1234567',
            'id_document': pdf('id.pdf'), 'ownership_document': pdf('title.pdf'),
        }, format='multipart'), 201)
        self.as_user(self.admin)
        open_documents(self.client, 'kyc', kyc['id'])
        self.ok(self.client.post(f"/api/kyc/{kyc['id']}/approve/", {}, format='json'))
        for policy in self.client.get('/api/policies/', {'scope': 'all', 'status': 'pending'}).data:
            open_documents(self.client, 'policies', policy['id'])
            self.ok(self.client.post(f"/api/policies/{policy['id']}/verify/", {}, format='json'))
        owner.refresh_from_db()
        org = personal_organization_for(owner)  # created on first use, as the API does
        self.as_user(owner)
        self.ok(self.client.post(reverse('org-payouts-connect-onboarding', args=[org.id]), {
            'return_url': 'https://app.test/dashboard/payouts', 'refresh_url': 'https://app.test/dashboard/payouts',
        }, format='json'))
        account_id = OrganizationPaymentSettings.objects.get(organization=org).stripe_account_id
        # Owner finished Stripe onboarding; the account.updated event makes us re-read Stripe.
        self.stripe.accounts[account_id] = {'transfers': 'active', 'payouts': 'active', 'requirements_status': 'none', 'requirements_due': [], 'requirements_errors': False}
        self.webhook({'id': f'evt_acct_{org.id}', 'type': 'account.updated', 'data': {'object': {'id': account_id}}})
        # Nothing is live until the owner presses Publish.
        self.as_user(owner)
        mine = self.client.get('/api/vehicles/mine/')
        self.assertEqual(mine.status_code, 200, mine.data)
        for draft in mine.data:
            if draft['can_publish']:
                self.ok(self.client.post(f"/api/vehicles/{draft['id']}/publish/", {}, format='json'))
        return org

    def add_licence(self, user):
        self.as_user(user)
        lic = self.ok(self.client.post('/api/licenses/', {
            'legal_name': 'Renter Person', 'license_number': 'L9988776', 'issuing_country': 'US',
            'issuing_region': 'ID', 'expiry_date': str(date.today() + timedelta(days=900)),
            'date_of_birth': '1985-04-02', 'front_image': png('front.png'),
        }, format='multipart'), 201)
        self.as_user(self.admin)
        open_documents(self.client, 'licenses', lic['id'])
        self.ok(self.client.post(f"/api/licenses/{lic['id']}/approve/", {}, format='json'))

    @patch('stripe.Webhook.construct_event')
    def webhook(self, event, construct):
        construct.return_value = event
        self.client.force_authenticate(None)
        return self.ok(self.client.post(reverse('stripe_webhook'), event, format='json',
                                        HTTP_STRIPE_SIGNATURE='sig_test'))

    def book(self, renter, car_id, start_days=10, nights=2):
        self.as_user(renter)
        start = date.today() + timedelta(days=start_days)
        quote = self.ok(self.client.get('/api/bookings/quote/', {
            'vehicle': car_id, 'start_date': str(start), 'end_date': str(start + timedelta(days=nights)),
        }))
        booking = self.ok(self.client.post('/api/bookings/', {
            'vehicle': car_id, 'start_date': str(start), 'end_date': str(start + timedelta(days=nights)),
        }, format='json'), 201)
        self.assertEqual(D(booking['total_amount']), D(quote['total']))
        return booking

    def hold(self, renter, booking_id):
        """The card step as Stripe reports it: the card is held (manual capture). Returns the booking status."""
        self.as_user(renter)
        payment = self.ok(self.client.post('/api/payments/', {'booking_id': booking_id}, format='json',
                                           HTTP_IDEMPOTENCY_KEY=f'pay-{booking_id}'), 201)
        self.stripe.set_status(payment['transaction_id'], 'requires_capture')
        self.webhook({'id': f'evt_pi_{booking_id}', 'type': 'payment_intent.amount_capturable_updated',
                      'data': {'object': {'id': payment['transaction_id']}}})
        self.as_user(renter)
        return Payment.objects.get(id=payment['id']), self.client.get(f'/api/bookings/{booking_id}/').data['status']

    def pay(self, renter, booking_id):
        """Card held and, everything being approved already, charged at once."""
        payment, status = self.hold(renter, booking_id)
        self.assertEqual(status, 'confirmed')
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        return payment

    def move_start(self, booking_id, hours_from_now, nights=2):
        start = timezone.now() + timedelta(hours=hours_from_now)
        Booking.objects.filter(id=booking_id).update(start_at=start, end_at=start + timedelta(days=nights))

    def charges(self):
        return [kw for name, kw in self.stripe.calls if name == 'charge_customer']


class CollectorJourneyTests(E2EBase):
    def test_list_1977_car_get_approved_rent_pay_complete_and_pay_out(self):
        owner = self.signup('owner1977@test.com')
        car = self.list_car(owner, make='Chevrolet', model='Corvette', rate='250.00')
        self.list_car(owner, make='Ford', model='Bronco', rate='180.00', policy='strict')

        # Not public until the owner is approved and payouts are ready.
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"/api/vehicles/{car['id']}/").status_code, 404)
        self.verify_owner(owner)
        self.client.force_authenticate(None)
        public = self.client.get('/api/vehicles/', {'era': 'classic'}).data
        public = public['results'] if isinstance(public, dict) else public
        self.assertEqual({c['make'] for c in public}, {'Chevrolet', 'Ford'})

        renter = self.signup('renter@test.com')
        self.add_licence(renter)
        booking = self.book(renter, car['id'], start_days=10, nights=2)
        self.assertEqual(booking['status'], 'awaiting_payment')  # instant book
        self.assertEqual(D(booking['subtotal']), D('500.00'))      # owner's own price, not a package
        payment = self.pay(renter, booking['id'])
        self.assertEqual(payment.amount, D(booking['total_amount']))
        self.assertEqual(self.charges()[0]['currency'].upper(), 'USD')

        # Trip: pickup opens 2 hours before; the renter records it with photos, the owner confirms; the trip
        # starts. The return is recorded the same way and the trip ends.
        self.move_start(booking['id'], hours_from_now=1)
        url = f"/api/bookings/{booking['id']}/checks/"

        def record(kind, odometer, fuel):
            return {'kind': kind, 'odometer': odometer, 'fuel_level': fuel, 'early_return_ok': 'true',
                    'photos': [png('front.png'), png('back.png'), png('odometer.png')],
                    'photo_kinds': ['car', 'car', 'odometer']}

        self.as_user(renter)
        self.ok(self.client.post(url, record('check_in', 48210, 100), format='multipart'), 201)
        self.assertEqual(Booking.objects.get(id=booking['id']).status, Booking.Status.CONFIRMED)
        self.as_user(owner)
        self.ok(self.client.post(url, {'kind': 'check_in', 'confirm': 'true'}, format='multipart'), 201)
        self.assertEqual(Booking.objects.get(id=booking['id']).status, Booking.Status.IN_PROGRESS)
        self.as_user(renter)
        self.ok(self.client.post(url, record('check_out', 48390, 75), format='multipart'), 201)
        self.as_user(owner)
        self.ok(self.client.post(url, {'kind': 'check_out', 'confirm': 'true', 'early_return_ok': 'true'},
                                 format='multipart'), 201)
        self.assertEqual(Booking.objects.get(id=booking['id']).status, Booking.Status.COMPLETED)

        # Not paid before 24h; paid once due: 85% of the rental (15% commission), from the charge.
        self.assertEqual(release_due_payouts(), 0)
        Payment.objects.filter(id=payment.id).update(payout_due_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(release_due_payouts(), 1)
        transfers = [kw for name, kw in self.stripe.calls if name == 'transfer_to_host']
        self.assertEqual(len(transfers), 1)
        self.assertEqual(D(str(transfers[0]['amount'])), D('425.00'))
        self.assertEqual(transfers[0]['source_transaction'], payment.charge_id)  # funds from this charge
        payment.refresh_from_db()
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.PAID)
        self.assertEqual(release_due_payouts(), 0)  # never twice

        # Both sides can review.
        self.as_user(renter)
        self.ok(self.client.post(f"/api/bookings/{booking['id']}/reviews/", {'rating': 5, 'comment': 'Superb.'},
                                 format='json'), 201)
        self.as_user(owner)
        self.ok(self.client.post(f"/api/bookings/{booking['id']}/reviews/", {'rating': 5, 'comment': 'Careful.'},
                                 format='json'), 201)

    def test_same_account_rents_out_its_car_and_rents_someone_elses(self):
        me = self.signup('me@test.com')
        my_car = self.list_car(me, make='Chevrolet', model='Corvette', rate='250.00')
        self.verify_owner(me)
        other = self.signup('other@test.com')
        their_car = self.list_car(other, make='Pontiac', model='Firebird', rate='150.00', instant=False)
        self.verify_owner(other)
        self.add_licence(me)
        self.add_licence(other)

        # Someone rents my car.
        mine = self.book(other, my_car['id'], start_days=12)
        self.pay(other, mine['id'])
        # I rent theirs (request to book: my card is held, they accept, then it is charged).
        theirs = self.book(me, their_car['id'], start_days=20)
        self.assertEqual(theirs['status'], 'awaiting_payment')
        self.assertEqual(self.hold(me, theirs['id'])[1], 'held')
        self.as_user(other)
        self.assertEqual(self.ok(self.client.post(f"/api/bookings/{theirs['id']}/accept/"))['status'],
                         'confirmed')

        self.as_user(me)
        as_renter = self.client.get('/api/bookings/', {'as': 'renter'}).data
        as_owner = self.client.get('/api/bookings/', {'as': 'owner'}).data
        ids = lambda rows: [b['id'] for b in (rows['results'] if isinstance(rows, dict) else rows)]  # noqa: E731
        self.assertEqual(ids(as_renter), [theirs['id']])
        self.assertEqual(ids(as_owner), [mine['id']])
        # I cannot book my own car.
        self.as_user(me)
        start = date.today() + timedelta(days=40)
        res = self.client.post('/api/bookings/', {'vehicle': my_car['id'], 'start_date': str(start),
                                                  'end_date': str(start + timedelta(days=1))}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_canadian_car_is_priced_charged_and_paid_out_in_cad(self):
        owner = self.signup('toronto@test.com', country='CA')
        car = self.list_car(owner, make='Mercury', model='Cougar', rate='300.00', state='ON', city='Toronto')
        self.assertEqual(car['currency'], 'CAD')
        self.assertEqual(car['country'], 'CA')
        self.verify_owner(owner)
        renter = self.signup('renter-ca@test.com')
        self.add_licence(renter)
        booking = self.book(renter, car['id'], start_days=10, nights=1)
        self.assertEqual(booking['currency'], 'CAD')
        self.assertEqual(booking['timezone'], 'America/Toronto')
        payment = self.pay(renter, booking['id'])
        self.assertEqual(payment.currency, 'CAD')
        self.assertEqual(self.charges()[0]['currency'].upper(), 'CAD')

        Booking.objects.filter(id=booking['id']).update(status=Booking.Status.COMPLETED,
                                                        completed_at=timezone.now() - timedelta(days=2))
        Payment.objects.filter(id=payment.id).update(payout_due_at=timezone.now() - timedelta(days=1))
        self.assertEqual(release_due_payouts(), 1)
        transfer = [kw for name, kw in self.stripe.calls if name == 'transfer_to_host'][0]
        self.assertEqual(transfer['currency'].upper(), 'CAD')
        self.assertEqual(D(str(transfer['amount'])), D('255.00'))


class CancellationPolicyTests(E2EBase):
    """Each rule of the brief, through cancel_preview then cancel (the refund actually sent to Stripe)."""

    def setUp(self):
        super().setUp()
        self.owner = make_user()
        self.org = make_org(self.owner)
        self.flexible = make_car(self.org, daily_rate='100.00', policy='flexible')
        self.strict = make_car(self.org, daily_rate='100.00', policy='strict')
        self.renter = make_user()

    def _cancel(self, car, hours_before_pickup, *, actor=None, expected_percent):
        booking = self.book(self.renter, car.id, start_days=30, nights=2)
        payment = self.pay(self.renter, booking['id'])
        self.move_start(booking['id'], hours_from_now=hours_before_pickup)
        self.as_user(actor or self.renter)
        preview = self.ok(self.client.get(f"/api/bookings/{booking['id']}/cancel_preview/"))
        self.assertEqual(D(preview['refund_percent']), D(expected_percent))
        before = len([1 for name, _ in self.stripe.calls if name == 'refund_payment'])
        result = self.ok(self.client.post(f"/api/bookings/{booking['id']}/cancel/", {'reason': 'test'}, format='json'))
        expected = (payment.amount * D(expected_percent) / 100).quantize(D('0.01'))
        self.assertEqual(D(result['refund_amount']), expected)
        self.assertEqual(D(preview['refund_amount']), expected)
        refunds = [kw for name, kw in self.stripe.calls if name == 'refund_payment'][before:]
        if expected:
            self.assertEqual(len(refunds), 1)
            self.assertEqual(D(str(refunds[0]['amount'])), expected)
        else:
            self.assertEqual(refunds, [])
        self.assertEqual(Booking.objects.get(id=booking['id']).status, Booking.Status.CANCELLED)

    def test_flexible_full_refund_more_than_24h_before(self):
        self._cancel(self.flexible, 48, expected_percent='100')

    def test_flexible_half_refund_inside_24h(self):
        self._cancel(self.flexible, 10, expected_percent='50')

    def test_strict_full_refund_more_than_7_days_before(self):
        self._cancel(self.strict, 24 * 8, expected_percent='100')

    def test_strict_half_refund_between_7_days_and_48h(self):
        self._cancel(self.strict, 24 * 3, expected_percent='50')

    def test_strict_no_refund_inside_48h(self):
        self._cancel(self.strict, 24, expected_percent='0')

    def test_owner_cancel_is_always_full_refund(self):
        self._cancel(self.strict, 5, actor=self.owner, expected_percent='100')

    def test_no_renter_refund_after_pickup(self):
        booking = self.book(self.renter, self.flexible.id, start_days=30)
        self.pay(self.renter, booking['id'])
        self.move_start(booking['id'], hours_from_now=-2)
        self.as_user(self.renter)
        res = self.client.get(f"/api/bookings/{booking['id']}/cancel_preview/")
        if res.status_code == 200:
            self.assertEqual(D(res.data['refund_percent']), D('0'))
        else:
            self.assertEqual(res.status_code, 400)


class SaleJourneyTests(E2EBase):
    def test_sell_one_1977_car_with_counter_offer_and_offer_on_another(self):
        seller = self.signup('seller@test.com')
        car = self.list_car(seller, make='Chevrolet', model='Corvette', rate='250.00')
        self.verify_owner(seller)
        self.as_user(seller)
        listing = self.ok(self.client.post('/api/sale-listings/', {
            'vehicle': car['id'], 'title': '1977 Chevrolet Corvette', 'year': 1977, 'make': 'Chevrolet',
            'model': 'Corvette', 'state': 'ID', 'city': 'Boise', 'asking_price': '32000.00', 'negotiable': True,
            'vin': '1Z37L7S400001', 'title_status': 'clean', 'description': 'Two owners.',
        }, format='json'), 201)
        self.assertEqual(listing['currency'], 'USD')
        self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/add_image/", {'image': png()},
                                 format='multipart'), 201)
        self.assertEqual(self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/publish/"))['status'], 'active')

        buyer = self.signup('buyer@test.com')
        self.client.force_authenticate(None)
        public = self.ok(self.client.get(f"/api/sale-listings/{listing['id']}/"))
        self.assertNotIn('vin', public)
        self.assertTrue(public['vin_masked'].endswith('0001'))

        self.as_user(buyer)
        offer = self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/offers/",
                                         {'amount': '28000.00', 'message': 'Cash buyer'}, format='json'), 201)
        self.as_user(seller)
        counter = self.ok(self.client.post(f"/api/offers/{offer['id']}/counter/",
                                           {'amount': '30500.00', 'message': 'Meet me here'}, format='json'))
        self.assertEqual(counter['made_by'], 'seller')
        self.as_user(buyer)
        self.assertIsNone(self.client.get(f"/api/offers/{counter['id']}/").data['contacts'])
        accepted = self.ok(self.client.post(f"/api/offers/{counter['id']}/accept/"))
        self.assertEqual(accepted['status'], 'accepted')
        self.assertEqual(accepted['contacts']['seller']['email'], 'seller@test.com')
        self.assertEqual(SaleListing.objects.get(id=listing['id']).status, SaleListing.Status.UNDER_OFFER)

        # While under offer the car is not rentable; after the sale it is unlisted.
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"/api/vehicles/{car['id']}/").status_code, 404)
        self.as_user(seller)
        self.assertEqual(self.ok(self.client.post(f"/api/sale-listings/{listing['id']}/mark_sold/"))['status'], 'sold')
        # No money moved through the platform for the sale.
        self.assertEqual([n for n, _ in self.stripe.calls if n in ('charge_customer', 'transfer_to_host')], [])

        # The seller also makes an offer on someone else's car (one account buys too).
        other = self.signup('other-seller@test.com')
        self.verify_owner(other)
        self.as_user(other)
        theirs = self.ok(self.client.post('/api/sale-listings/', {
            'title': '1977 Ford Bronco', 'year': 1977, 'make': 'Ford', 'model': 'Bronco', 'state': 'BC',
            'city': 'Vancouver', 'country': 'CA', 'asking_price': '45000.00', 'negotiable': True,
            'title_status': 'clean',
        }, format='json'), 201)
        self.ok(self.client.post(f"/api/sale-listings/{theirs['id']}/add_image/", {'image': png()},
                                 format='multipart'), 201)
        self.ok(self.client.post(f"/api/sale-listings/{theirs['id']}/publish/"))
        self.as_user(seller)
        mine = self.ok(self.client.post(f"/api/sale-listings/{theirs['id']}/offers/", {'amount': '41000.00'},
                                        format='json'), 201)
        self.assertEqual(mine['currency'], theirs['currency'])
        self.assertEqual(mine['viewer_party'], 'buyer')


class SeedDataTests(APITestCase):
    def test_seed_creates_the_brief_scenario_and_is_idempotent(self):
        import os

        from django.core.management import call_command

        tmp = tempfile.mkdtemp(prefix='vrc-seed-')
        self.addCleanup(shutil.rmtree, tmp, True)
        with override_settings(MEDIA_ROOT=tmp, ENVIRONMENT='development'), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', verbosity=0)
            call_command('seed_demo_data', verbosity=0)
        owner = User.objects.get(email='owner@example.com')
        # Demo accounts can book, list, offer and message right away (email counts as verified).
        for email in ('admin@example.com', 'owner@example.com', 'owner.ca@example.com', 'renter@example.com'):
            self.assertTrue(User.objects.get(email=email).email_verified, email)
        cars = self.client.get('/api/vehicles/').data
        cars = cars['results'] if isinstance(cars, dict) else cars
        mine = [c for c in cars if c['owner'] and c['year'] == 1977]
        self.assertEqual(sorted(c['make'] for c in mine), ['Cadillac', 'Chevrolet'])  # both publicly bookable
        self.assertEqual({c['make']: c['seats'] for c in mine}, {'Chevrolet': 2, 'Cadillac': 6})
        self.assertEqual({c['currency'] for c in cars}, {'USD', 'CAD'})
        listings = self.client.get('/api/sale-listings/').data
        listings = listings['results'] if isinstance(listings, dict) else listings
        self.assertGreaterEqual(len(listings), 3)
        # Sam sells the 1977 Cadillac (also for rent); seeding twice made no duplicates.
        self.assertEqual(
            sorted(SaleListing.objects.filter(organization__owner=owner).values_list('year', 'make')),
            [(1977, 'Cadillac')])
        # Running it twice created nothing twice: one account per demo owner, plus renter and admin.
        import json
        from pathlib import Path

        import accounts.management.commands.seed_demo_data as seed
        manifest = json.loads((Path(seed.__file__).parent / 'demo_photos' / 'manifest.json').read_text(encoding='utf-8'))
        owners = {e['owner']['email'] for e in manifest}
        self.assertEqual(SaleListing.objects.count(), sum(1 for e in manifest if e.get('for_sale')))
        self.assertEqual(User.objects.filter(email__endswith='@example.com').count(), len(owners) + 2)
