"""Approximate car coordinates, geocoding by provider key, and distance search."""

import json
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from assets.models import Vehicle
from vrcrides.geocoding import approximate, geocode, haversine_km
from vrcrides.testing import make_user, owner_with_car


class _FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def mapbox_answer(lng, lat):
    return _FakeResponse({'features': [{'geometry': {'type': 'Point', 'coordinates': [lng, lat]}}]})


class GeocodeTests(TestCase):
    def test_coordinates_are_rounded_to_about_a_kilometre(self):
        self.assertEqual(approximate(43.615021, -116.202316), (Decimal('43.62'), Decimal('-116.20')))

    def test_without_a_key_known_cities_use_the_built_in_table(self):
        lat, lng = geocode(country='US', state='ID', city='Boise', postal_code='83702')
        self.assertAlmostEqual(float(lat), 43.62, delta=0.05)
        self.assertAlmostEqual(float(lng), -116.20, delta=0.05)
        self.assertIsNone(geocode(country='US', state='ID', city='Nowheresville', postal_code=''))

    @override_settings(GEOCODING_PROVIDER='mapbox', GEOCODING_API_KEY='pk.test')
    def test_mapbox_uses_postal_code_and_city_never_the_street_address(self):
        with patch('vrcrides.geocoding.urlopen', return_value=mapbox_answer(-79.383935, 43.653482)) as call:
            lat, lng = geocode(country='CA', state='ON', city='Toronto', postal_code='M5V 2T6')
        url = call.call_args[0][0].full_url if hasattr(call.call_args[0][0], 'full_url') else call.call_args[0][0]
        self.assertIn('country=ca', url)
        self.assertIn('M5V', url)
        self.assertEqual((lat, lng), (Decimal('43.65'), Decimal('-79.38')))

    @override_settings(GEOCODING_PROVIDER='mapbox', GEOCODING_API_KEY='pk.test')
    def test_provider_failure_falls_back_to_the_table(self):
        with patch('vrcrides.geocoding.urlopen', side_effect=OSError('down')):
            self.assertIsNotNone(geocode(country='US', state='ID', city='Boise', postal_code=''))

    def test_haversine(self):
        self.assertAlmostEqual(haversine_km(43.62, -116.20, 47.61, -122.33), 653, delta=10)


class VehicleCoordinatesTests(APITestCase):
    def test_new_car_gets_approximate_coordinates_and_no_exact_address_is_public(self):
        owner, org, car = owner_with_car(city='Boise', state='ID')
        car.address_line = '1234 Exact Street'
        car.postal_code = '83702'
        car.save()
        self.client.force_authenticate(owner)
        response = self.client.patch(f'/api/vehicles/{car.id}/', {'city': 'Boise'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        car.refresh_from_db()
        self.assertIsNotNone(car.approx_latitude)
        self.assertEqual(car.approx_latitude, car.approx_latitude.quantize(Decimal('0.01')))
        self.client.force_authenticate(make_user())
        public = self.client.get(f'/api/vehicles/{car.id}/').data
        self.assertIn('approx_latitude', public)
        self.assertNotIn('address_line', public)
        self.assertNotIn('postal_code', public)
        self.assertNotIn('1234 Exact', json.dumps(public, default=str))

    def test_moving_the_car_updates_coordinates(self):
        owner, org, car = owner_with_car(city='Boise', state='ID')
        self.client.force_authenticate(owner)
        self.client.patch(f'/api/vehicles/{car.id}/', {'city': 'Boise'}, format='json')
        self.client.patch(f'/api/vehicles/{car.id}/', {'city': 'Seattle', 'state': 'WA'}, format='json')
        car.refresh_from_db()
        self.assertAlmostEqual(float(car.approx_latitude), 47.61, delta=0.05)

    def test_backfill_command(self):
        from io import StringIO

        from django.core.management import call_command

        owner, org, car = owner_with_car(city='Toronto', state='ON', country='CA', org_country='CA')
        Vehicle.objects.filter(pk=car.pk).update(approx_latitude=None, approx_longitude=None)
        out = StringIO()
        call_command('geocode_vehicles', stdout=out)
        car.refresh_from_db()
        self.assertIsNotNone(car.approx_latitude)
        self.assertIn('Located 1', out.getvalue())


class DistanceSearchTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.boise = owner_with_car(city='Boise', state='ID')
        from vrcrides.testing import make_car

        self.slc = make_car(self.org, city='Salt Lake City', state='UT')  # about 470 km from Boise
        self.nowhere = make_car(self.org, city='Nowheresville', state='ID')
        for car in (self.boise, self.slc, self.nowhere):
            car.save()
        from assets.geo_tasks import locate_vehicle

        for car in (self.boise, self.slc, self.nowhere):
            locate_vehicle(car.pk)

    def ids(self, response):
        data = response.data
        rows = data['results'] if isinstance(data, dict) and 'results' in data else data
        return [r['id'] for r in rows], rows

    def test_radius_and_nearest_first(self):
        ids, rows = self.ids(self.client.get('/api/vehicles/', {'lat': '43.6', 'lng': '-116.2', 'radius_km': '50'}))
        self.assertEqual(ids, [self.boise.id])
        self.assertLess(rows[0]['distance_km'], 10)
        ids, rows = self.ids(self.client.get('/api/vehicles/', {'lat': '43.6', 'lng': '-116.2', 'radius_km': '500'}))
        self.assertEqual(ids, [self.boise.id, self.slc.id])
        self.assertLess(rows[0]['distance_km'], rows[1]['distance_km'])

    def test_near_a_city(self):
        ids, _ = self.ids(self.client.get('/api/vehicles/', {'near': 'Salt Lake City', 'country': 'US', 'radius_km': '50'}))
        self.assertEqual(ids, [self.slc.id])

    def test_radius_is_capped_at_500_km(self):
        ids, _ = self.ids(self.client.get('/api/vehicles/', {'lat': '47.61', 'lng': '-122.33', 'radius_km': '5000'}))
        self.assertEqual(ids, [])  # Seattle: Boise (650 km) and Salt Lake City are beyond the 500 km cap

    def test_unknown_place_and_bad_numbers(self):
        self.assertEqual(self.client.get('/api/vehicles/', {'near': 'Atlantis'}).status_code, 400)
        self.assertEqual(self.client.get('/api/vehicles/', {'lat': '999', 'lng': '0'}).status_code, 400)

    def test_list_without_location_still_returns_cars_without_coordinates(self):
        ids, rows = self.ids(self.client.get('/api/vehicles/'))
        self.assertIn(self.nowhere.id, ids)
        self.assertNotIn('distance_km', rows[0])

    def test_map_meta(self):
        self.assertEqual(self.client.get('/api/meta/map/').data, {'provider': 'none'})
