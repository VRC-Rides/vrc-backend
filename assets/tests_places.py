"""Any real town, ZIP or postal area, state or province works in search; same-name towns ask
which one; Where suggestions include real towns."""

import importlib
from decimal import Decimal

from django.apps import apps
from django.db import connection
from django.test import TestCase
from rest_framework.test import APITestCase

from assets.geo_tasks import locate_vehicle
from assets.models import Vehicle
from marketplace.models import SaleListing
from vrcrides import places
from vrcrides.geocoding import geocode
from vrcrides.testing import make_car, make_org, make_user


class PlaceListTests(TestCase):
    def test_geocode_falls_back_to_the_offline_list(self):
        for kwargs, near in (({'city': 'Meridian', 'state': 'ID'}, (43.61, -116.39)),
                             ({'city': 'Nampa'}, (43.58, -116.56)),
                             ({'postal_code': '83642'}, (43.61, -116.39))):
            lat, lng = geocode(country='US', **kwargs)
            self.assertAlmostEqual(float(lat), near[0], delta=0.1)
            self.assertAlmostEqual(float(lng), near[1], delta=0.1)
            self.assertEqual(lat, lat.quantize(Decimal('0.01')))
        self.assertIsNone(geocode(country='US', city='Nowheresville'))

    def test_a_state_given_beats_the_city_table(self):
        lat, lng = geocode(country='US', state='ME', city='Portland')
        self.assertGreater(float(lat), 43.0)
        self.assertGreater(float(lng), -71.0)  # Maine, not Oregon

    def test_canadian_postal_area(self):
        lat, lng = geocode(country='CA', postal_code='M5V 2T6')
        self.assertAlmostEqual(float(lat), 43.64, delta=0.1)


class WhereSearchTests(APITestCase):
    def setUp(self):
        org = make_org(make_user())
        self.boise = make_car(org, city='Boise')
        locate_vehicle(self.boise.pk)

    def place(self, near, mode='rent', **extra):
        response = self.client.get('/api/search/', {'near': near, 'mode': mode, **extra})
        self.assertEqual(response.status_code, 200)
        return response.data['place'], response.data

    def test_real_towns_are_found(self):
        for text, city, state in (('Meridian', 'Meridian', 'ID'), ('Meridian, ID', 'Meridian', 'ID'),
                                  ('Nampa', 'Nampa', 'ID'), ('Spokane', 'Spokane', 'WA'),
                                  ('83642', 'Meridian', 'ID'), ('nampa id', None, None)):
            place, _ = self.place(text)
            if city is None:
                continue
            self.assertFalse(place.get('unknown'), text)
            self.assertEqual((place['city'], place['state']), (city, state), text)
            self.assertEqual(place['country'], 'US')
            self.assertEqual(place['unit'], 'mi')

    def test_long_beach_is_one_of_several(self):
        place, _ = self.place('Long Beach')
        self.assertTrue(place['ambiguous'])
        self.assertEqual(place['choices'][0]['label'], 'Long Beach, CA')

    def test_canadian_postal_area_and_province(self):
        place, _ = self.place('M5V 2T6')
        self.assertEqual((place['country'], place['unit']), ('CA', 'km'))
        self.assertEqual(place['state'], 'ON')
        place, _ = self.place('British Columbia')
        self.assertEqual((place['kind'], place['state'], place['unit']), ('state', 'BC', 'km'))
        place, _ = self.place('Ontario')
        self.assertEqual(place['kind'], 'state')

    def test_portland_asks_which_one(self):
        place, _ = self.place('Portland')
        self.assertTrue(place['ambiguous'])
        labels = [c['label'] for c in place['choices']]
        self.assertEqual(labels[:2], ['Portland, OR', 'Portland, ME'])
        self.assertEqual(place['choices'][0], {'label': 'Portland, OR', 'near': 'Portland, OR', 'country': 'US'})
        place, _ = self.place('Portland, ME')
        self.assertFalse(place.get('ambiguous'))
        self.assertEqual(place['state'], 'ME')

    def test_the_list_endpoints_still_answer_for_an_ambiguous_name(self):
        self.assertEqual(self.client.get('/api/vehicles/', {'near': 'Portland'}).status_code, 200)
        self.assertEqual(self.client.get('/api/sale-listings/', {'near': 'Portland'}).status_code, 200)

    def test_a_town_with_cars_wins_a_shared_name(self):
        make_car(make_org(make_user()), city='Portland', state='ME')
        place, _ = self.place('Portland')
        self.assertFalse(place.get('ambiguous'))
        self.assertEqual(place['state'], 'ME')

    def test_a_state_with_cars_lists_them(self):
        for text in ('Idaho', 'ID'):
            place, data = self.place(text)
            self.assertEqual((place['kind'], place['state'], place['label'], place['city']), ('state', 'ID', 'Idaho', None))
            self.assertEqual(data['total'], 1)
        response = self.client.get('/api/vehicles/', {'near': 'Idaho'})
        self.assertEqual([r['id'] for r in response.data['results']], [self.boise.id])

    def test_a_state_without_cars_shows_the_nearest(self):
        place, data = self.place('Oregon')
        self.assertEqual(data['total'], 0)
        nearest = data['help']['nearest']
        self.assertEqual([c['id'] for c in nearest], [self.boise.id])
        self.assertGreater(nearest[0]['distance_km'], 100)

    def test_a_state_for_sale(self):
        owner = make_user()
        SaleListing.objects.create(organization=make_org(owner), created_by=owner, year=1965, make='Ford',
                                   model='Mustang', asking_price='20000', country='US', state='ID', city='Boise',
                                   status='active')
        place, data = self.place('Idaho', mode='buy')
        self.assertEqual(data['total'], 1)

    def test_unknown_text_is_still_unknown(self):
        place, data = self.place('Zxqvland')
        self.assertTrue(place['unknown'])

    def test_small_typo_in_a_real_town(self):
        place, _ = self.place('Spokan')
        self.assertFalse(place.get('unknown'), place)
        place, _ = self.place('Meridan')
        self.assertEqual(place['city'], 'Meridian')

    def test_sale_listing_in_a_small_town_is_found_by_distance(self):
        owner = make_user()
        SaleListing.objects.create(organization=make_org(owner), created_by=owner, year=1965, make='Ford',
                                   model='Mustang', asking_price='20000', country='US', state='ID', city='Meridian',
                                   status='active')
        response = self.client.get('/api/sale-listings/', {'near': 'Nampa', 'radius_km': 40})
        self.assertEqual(response.data['count'], 1)


class SuggestionTests(APITestCase):
    def setUp(self):
        org = make_org(make_user())
        self.mer = make_car(org, city='Meridian', state='ID')
        self.boise = make_car(org, city='Boise')

    def suggest(self, q, **extra):
        response = self.client.get('/api/places/', {'q': q, **extra})
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_cities_with_cars_come_first_then_real_towns(self):
        items = self.suggest('mer')
        self.assertEqual(items[0], {'label': 'Meridian, ID', 'near': 'Meridian, ID', 'country': 'US',
                                    'count': 1, 'kind': 'city'})
        labels = [i['label'] for i in items]
        self.assertEqual(labels.count('Meridian, ID'), 1)
        self.assertIn('Merced, CA', labels)
        self.assertTrue(all(i['count'] == 0 for i in items[1:]))
        self.assertLessEqual(len(items), 8)

    def test_towns_without_cars_put_ordinary_towns_before_city_districts(self):
        labels = [i['label'] for i in self.suggest('merc')]
        self.assertNotEqual(labels[0], 'Mercier-Hochelaga-Maisonneuve, QC')
        Vehicle.objects.all().delete()
        items = self.suggest('mer')
        self.assertEqual(items[0]['label'], 'Meridian, ID')
        self.assertEqual(items[0]['kind'], 'town')

    def test_zip_and_state_and_mode(self):
        self.assertEqual(self.suggest('8364')[0]['kind'], 'postal')
        items = self.suggest('idah')
        self.assertEqual((items[0]['kind'], items[0]['label']), ('state', 'Idaho'))
        self.assertEqual(self.suggest('mer', mode='buy')[0]['count'], 0)
        self.assertEqual(self.suggest('m'), [])


class FillMissingLocationsTests(TestCase):
    def test_only_missing_coordinates_are_filled(self):
        org = make_org(make_user())
        blank = make_car(org, city='Nampa', state='ID')
        kept = make_car(org, city='Boise', state='ID')
        Vehicle.objects.filter(pk=kept.pk).update(approx_latitude=Decimal('1.23'), approx_longitude=Decimal('4.56'))
        Vehicle.objects.filter(pk=blank.pk).update(approx_latitude=None, approx_longitude=None)
        migration = importlib.import_module('assets.migrations.0008_fill_missing_locations')
        migration.fill_missing(apps, connection.schema_editor)
        blank.refresh_from_db()
        kept.refresh_from_db()
        self.assertAlmostEqual(float(blank.approx_latitude), 43.58, delta=0.1)
        self.assertEqual((kept.approx_latitude, kept.approx_longitude), (Decimal('1.23'), Decimal('4.56')))
