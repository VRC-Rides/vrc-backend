"""Phase 2: one account, owner pricing, collector-car fields, listing gate, calendar."""

import os
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from assets.models import Package, Vehicle
from bookings.models import Booking
from bookings.services import create_booking
from organizations.models import Organization
from payments.models import OrganizationPaymentSettings
from vrcrides.geo import era_for_year
from vrcrides.testing import StripeMixin, days_from_now, make_car, make_org, make_user, owner_with_car

CAR = {
    'year': 1977, 'make': 'Pontiac', 'model': 'Firebird', 'trim': 'Trans Am', 'registration_number': 'abc-1977',
    'country': 'US', 'state': 'Idaho', 'city': 'Boise', 'postal_code': '83702', 'daily_rate': '180.00',
    'security_deposit': '500.00', 'min_days': 1, 'drive_mode': 'self_drive', 'transmission': 'automatic',
    'address_line': '123 Garage Way', 'pickup_instructions': 'Side door code 4321',
}


class EraTests(APITestCase):
    def test_era_boundaries(self):
        self.assertEqual([era_for_year(y) for y in (1945, 1946, 1979, 1980, 2000, 2001)],
                         ['vintage', 'classic', 'classic', 'retro', 'retro', 'modern'])


class PublishedDateTests(APITestCase):
    def test_a_car_saved_live_by_a_script_counts_as_published_so_pausing_it_is_not_a_draft(self):
        # Seeds, the admin site and imports save cars live without pressing Publish.
        car = make_car(make_org(make_user('script.owner@example.com')))
        self.assertTrue(car.is_active)
        self.assertIsNotNone(car.published_at)
        car.is_active = False
        car.save(update_fields=['is_active'])
        car.refresh_from_db()
        self.assertIsNotNone(car.published_at)


class ListMyCarTests(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.member = make_user(first_name='Sam')
        self.client.force_authenticate(self.member)

    def test_signup_has_no_role_and_any_member_can_list(self):
        self.client.force_authenticate(None)
        res = self.client.post(reverse('auth_register'), {
            'email': 'new@vrc.test', 'password': 'Vintage!1977x', 'country': 'CA', 'role': 'host_staff',
        }, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        user = User.objects.get(email='new@vrc.test')
        self.assertEqual(user.role, User.Role.MEMBER)
        self.assertEqual(res.data['user']['organizations'], [])
        bad = self.client.post(reverse('auth_register'), {'email': 'in@vrc.test', 'password': 'Vintage!1977x',
                                                          'country': 'IN'}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_list_my_car_creates_personal_org_once(self):
        res = self.client.post(reverse('vehicle-list'), CAR, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['era'], 'classic')
        self.assertEqual(res.data['currency'], 'USD')
        self.assertEqual(res.data['state'], 'ID')
        self.assertEqual(res.data['timezone'], 'America/Boise')
        self.assertEqual(res.data['name'], '1977 Pontiac Firebird')
        self.assertEqual(res.data['registration_number'], 'ABC-1977')
        org = Organization.objects.get(owner=self.member)
        self.assertTrue(org.is_personal)
        res2 = self.client.post(reverse('vehicle-list'), {**CAR, 'registration_number': 'XYZ-2'}, format='json')
        self.assertEqual(res2.status_code, 201)
        self.assertEqual(Organization.objects.filter(owner=self.member).count(), 1)
        self.assertEqual(len(self.client.get(reverse('vehicle-mine')).data), 2)

    def test_new_car_is_a_draft_without_the_switched_on_item(self):
        res = self.client.post(reverse('vehicle-list'), CAR, format='json')
        self.assertTrue(res.data['is_draft'])
        self.assertFalse(res.data['is_active'])
        self.assertFalse(res.data['can_publish'])
        checklist = {c['code']: c['done'] for c in res.data['checklist']}
        self.assertEqual(checklist, {'owner_approved': False, 'payouts_enabled': False, 'daily_rate': True,
                                     'photo': False, 'not_under_offer': True, 'not_hidden': True})
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(reverse('vehicle-list')).data['results'], [])
        self.assertEqual(self.client.get(reverse('vehicle-detail', args=[res.data['id']])).status_code, 404)

    def test_client_cannot_create_a_car_already_switched_on(self):
        res = self.client.post(reverse('vehicle-list'), {**CAR, 'is_active': True}, format='json')
        self.assertFalse(Vehicle.objects.get(pk=res.data['id']).is_active)

    def test_completing_the_list_does_not_put_the_car_live_and_publish_does(self):
        res = self.client.post(reverse('vehicle-list'), CAR, format='json')
        url = reverse('vehicle-detail', args=[res.data['id']])
        publish = reverse('vehicle-publish', args=[res.data['id']])
        early = self.client.post(publish)
        self.assertEqual(early.status_code, 400)
        self.assertIn('photo', str(early.data).lower())
        org = Organization.objects.get(owner=self.member)
        org.is_verified = True
        org.save()
        pay, _ = OrganizationPaymentSettings.objects.get_or_create(organization=org)
        pay.stripe_account_id, pay.stripe_payouts_enabled = 'acct_t', True
        pay.stripe_details_submitted = pay.stripe_charges_enabled = pay.stripe_transfers_active = True
        pay.save()
        Vehicle.objects.get(pk=res.data['id']).images.create(image='vehicles/x/photo.jpg', position=1)
        done = self.client.get(url)
        self.assertTrue(done.data['can_publish'])
        self.assertFalse(done.data['is_active'])
        self.assertFalse(done.data['is_listed'])
        direct = self.client.patch(url, {'is_active': True}, format='json')
        self.assertEqual(direct.status_code, 400)
        ok = self.client.post(publish)
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertTrue(ok.data['is_active'])
        self.assertTrue(ok.data['is_listed'])
        self.assertFalse(ok.data['is_draft'])
        self.assertIn('active', [c['code'] for c in ok.data['checklist']])
        paused = self.client.patch(url, {'is_active': False}, format='json')
        self.assertFalse(paused.data['is_active'])
        self.assertFalse(paused.data['is_draft'])
        back = self.client.patch(url, {'is_active': True}, format='json')
        self.assertEqual(back.status_code, 200, back.data)

    def test_turning_a_paused_car_on_needs_a_photo_and_a_daily_rate(self):
        res = self.client.post(reverse('vehicle-list'), CAR, format='json')
        Vehicle.objects.filter(pk=res.data['id']).update(published_at=timezone.now(), is_active=False)
        url = reverse('vehicle-detail', args=[res.data['id']])
        no_photo = self.client.patch(url, {'is_active': True}, format='json')
        self.assertEqual(no_photo.status_code, 400)
        self.assertIn('photo', str(no_photo.data).lower())
        self.assertFalse(Vehicle.objects.get(pk=res.data['id']).is_active)
        Vehicle.objects.filter(pk=res.data['id']).update(daily_rate=None)
        no_rate = self.client.patch(url, {'is_active': True}, format='json')
        self.assertEqual(no_rate.status_code, 400)
        self.assertIn('daily rate', str(no_rate.data).lower())
        Vehicle.objects.get(pk=res.data['id']).images.create(image='vehicles/x/photo.jpg', position=1)
        ok = self.client.patch(url, {'is_active': True, 'daily_rate': '150.00'}, format='json')
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertTrue(ok.data['is_active'])

    def test_checklist_labels_are_true_when_ticked_and_say_what_to_do_when_not(self):
        res = self.client.post(reverse('vehicle-list'), CAR, format='json')
        items = {c['code']: c for c in res.data['checklist']}
        self.assertEqual(items['not_under_offer']['label'], 'Not under offer or sold')
        self.assertTrue(items['not_under_offer']['done'])
        self.assertEqual(items['daily_rate']['label'], 'Daily rate set')
        self.assertEqual(items['photo']['label'], 'At least one photo added')
        self.assertFalse(items['photo']['done'])
        self.assertEqual(items['photo']['todo'], 'Add at least one photo')
        for item in items.values():
            self.assertTrue(item['label'] and item['todo'])
            self.assertNotIn('under offer or sold', item['label'].lower().replace('not under offer or sold', ''))

    def test_canadian_car_validation(self):
        bad = self.client.post(reverse('vehicle-list'), {**CAR, 'country': 'CA', 'state': 'ID', 'postal_code': 'M5V 2T6'},
                               format='json')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('state', bad.data)
        bad_zip = self.client.post(reverse('vehicle-list'), {**CAR, 'country': 'CA', 'state': 'ON', 'postal_code': '83702'},
                                   format='json')
        self.assertIn('postal_code', bad_zip.data)
        ok = self.client.post(reverse('vehicle-list'), {**CAR, 'country': 'CA', 'state': 'Ontario',
                                                        'postal_code': 'm5v 2t6', 'registration_number': 'ON-1'},
                              format='json')
        self.assertEqual(ok.status_code, 201, ok.data)
        self.assertEqual((ok.data['currency'], ok.data['distance_unit'], ok.data['timezone']),
                         ('CAD', 'km', 'America/Toronto'))
        india = self.client.post(reverse('vehicle-list'), {**CAR, 'country': 'IN', 'registration_number': 'IN-1'},
                                 format='json')
        self.assertEqual(india.status_code, 400)

    def test_cannot_edit_or_delete_someone_elses_car(self):
        _, _, car = owner_with_car()
        self.assertEqual(self.client.patch(reverse('vehicle-detail', args=[car.id]), {'daily_rate': '1'},
                                           format='json').status_code, 404)
        self.assertEqual(self.client.delete(reverse('vehicle-detail', args=[car.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('vehicle-blocked-dates', args=[car.id]),
                                          {'start_date': '2030-01-01', 'end_date': '2030-01-02'}, format='json').status_code, 403)

    def test_cannot_list_for_foreign_org(self):
        other_org = make_org(make_user())
        res = self.client.post(reverse('vehicle-list'), {**CAR, 'organization': other_org.id}, format='json')
        self.assertEqual(res.status_code, 403)


class PublicPrivacyTests(StripeMixin, APITestCase):
    def test_registration_address_and_instructions_never_public(self):
        owner, org, car = owner_with_car(address_line='1 Secret St', pickup_instructions='Key under mat',
                                         postal_code='83702')
        for user in (None, make_user()):
            self.client.force_authenticate(user)
            for url in (reverse('vehicle-detail', args=[car.id]), reverse('vehicle-list')):
                body = str(self.client.get(url).data)
                self.assertNotIn(car.registration_number, body)
                self.assertNotIn('Secret St', body)
                self.assertNotIn('Key under mat', body)
                self.assertNotIn('83702', body)
        self.client.force_authenticate(owner)
        data = self.client.get(reverse('vehicle-detail', args=[car.id])).data
        self.assertEqual(data['registration_number'], car.registration_number)

    def test_pickup_shown_to_renter_only_after_confirmation(self):
        owner, org, car = owner_with_car(pickup_instructions='Key under mat')
        renter = make_user()
        start = days_from_now(4)
        booking = create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=1))
        self.client.force_authenticate(renter)
        self.assertIsNone(self.client.get(reverse('booking-detail', args=[booking.id])).data['pickup'])
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.CONFIRMED)
        self.assertEqual(self.client.get(reverse('booking-detail', args=[booking.id])).data['pickup']['instructions'],
                         'Key under mat')

    def test_existing_car_without_rate_is_unlisted(self):
        owner, org, car = owner_with_car(daily_rate=None)
        self.assertEqual(self.client.get(reverse('vehicle-list')).data['results'], [])
        renter = make_user()
        self.client.force_authenticate(renter)
        start = days_from_now(3)
        res = self.client.post(reverse('booking-list'), {'vehicle': car.id, 'start_at': start.isoformat(),
                                                         'end_at': (start + timedelta(days=1)).isoformat()}, format='json')
        self.assertEqual(res.status_code, 400)


class PricingAndAddonTests(StripeMixin, APITestCase):
    def test_addon_and_tax_flow_into_quote_and_receipt(self):
        owner, org, car = owner_with_car(daily_rate='100.00', country='CA', state='ON')
        addon = Package.objects.create(name='Wedding ribbons', vehicle=car, base_price=Decimal('50.00'))
        start = days_from_now(5)
        with patch.dict(os.environ, {'TAX_RATES_JSON': '{"CA-ON": "13"}'}):
            res = self.client.get(reverse('booking-quote'), {'vehicle': car.id, 'package': addon.id,
                                                             'start_at': start.isoformat(),
                                                             'end_at': (start + timedelta(days=2)).isoformat()})
            self.assertEqual(res.data['addon_amount'], '50.00')
            self.assertEqual(res.data['tax'], '32.50')  # 13% of 250
            self.assertEqual(res.data['total'], '282.50')
            renter = make_user()
            booking = create_booking(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=2),
                                     package=addon)
        self.assertEqual(booking.owner_payout_amount, Decimal('212.50'))  # 250 - 15%
        self.client.force_authenticate(renter)
        receipt = self.client.get(reverse('booking-receipt', args=[booking.id])).data
        self.assertEqual(receipt['currency'], 'CAD')
        self.assertIn({'label': 'Tax (13.000%)', 'amount': '32.50'}, receipt['lines'])
        self.assertNotIn('owner_payout', receipt)

    def test_tax_defaults_to_zero(self):
        owner, org, car = owner_with_car()
        start = days_from_now(5)
        res = self.client.get(reverse('booking-quote'), {'vehicle': car.id, 'start_at': start.isoformat(),
                                                         'end_at': (start + timedelta(days=1)).isoformat()})
        self.assertEqual(res.data['tax'], '0.00')

    def test_addon_from_another_car_rejected(self):
        owner, org, car = owner_with_car()
        _, _, other = owner_with_car()
        foreign = Package.objects.create(name='x', vehicle=other, base_price=Decimal('5'))
        start = days_from_now(5)
        res = self.client.get(reverse('booking-quote'), {'vehicle': car.id, 'package': foreign.id,
                                                         'start_at': start.isoformat(),
                                                         'end_at': (start + timedelta(days=1)).isoformat()})
        self.assertEqual(res.status_code, 400)


class CalendarTests(StripeMixin, APITestCase):
    def test_owner_blocks_dates_and_public_calendar_shows_them(self):
        owner, org, car = owner_with_car()
        self.client.force_authenticate(owner)
        start = (timezone.now() + timedelta(days=10)).date()
        res = self.client.post(reverse('vehicle-blocked-dates', args=[car.id]),
                               {'start_date': start.isoformat(), 'end_date': (start + timedelta(days=2)).isoformat(),
                                'reason': 'Car show'}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.client.force_authenticate(None)
        cal = self.client.get(reverse('vehicle-calendar', args=[car.id])).data
        self.assertEqual(cal[0]['kind'], 'blocked')
        self.assertNotIn('reason', cal[0])
        slots = self.client.get(reverse('vehicle-available-slots', args=[car.id]), {'after': start.isoformat()}).data
        self.assertGreater(slots[0]['start_date'], (start + timedelta(days=2)).isoformat())


class SearchTests(StripeMixin, APITestCase):
    def test_filters(self):
        owner = make_user()
        org = make_org(owner)
        a = make_car(org, year=1965, make='Ford', model='Mustang', daily_rate='150')
        b = make_car(org, year=1988, make='BMW', model='M3', daily_rate='300')
        make_car(org, year=1930, make='Ford', model='Model A', daily_rate='120', photo=False)  # unlisted
        ids = lambda params: [v['id'] for v in self.client.get(reverse('vehicle-list'), params).data['results']]  # noqa: E731
        self.assertEqual(ids({'era': 'classic'}), [a.id])
        self.assertEqual(ids({'make': 'ford'}), [a.id])
        self.assertEqual(sorted(ids({'year_min': 1960, 'year_max': 1990})), sorted([a.id, b.id]))
        self.assertEqual(ids({'price_max': '200'}), [a.id])
        self.assertEqual(ids({'q': 'mustang'}), [a.id])
        self.assertEqual(ids({'sort': '-price'}), [b.id, a.id])
