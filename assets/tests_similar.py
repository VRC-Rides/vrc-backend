"""Similar cars on a car page: nearest first, then the same era."""

from django.test import SimpleTestCase
from rest_framework.test import APITestCase

from assets.models import Vehicle
from marketplace.models import SaleListing, SaleListingImage
from vrcrides.geocoding import order_similar
from vrcrides.testing import make_car, make_org, make_user

BOISE = (43.62, -116.2)
NAMPA = (43.58, -116.56)
SEATTLE = (47.61, -122.33)
MIAMI = (25.76, -80.19)


class OrderSimilarTests(SimpleTestCase):
    def test_near_cars_first_then_same_era_then_rest(self):
        picked = order_similar(BOISE, 'classic', [
            ('far_same_era', MIAMI, 'classic'),
            ('far_other_era', SEATTLE, 'vintage'),
            ('nampa_other_era', NAMPA, 'vintage'),
            ('nowhere', None, 'classic'),
        ], limit=4)
        self.assertEqual([i for i, _ in picked], ['nampa_other_era', 'far_same_era', 'nowhere', 'far_other_era'])
        self.assertLess(picked[0][1], 60)


class SimilarCarsApiTests(APITestCase):
    def car(self, org, lat_lng, **kw):
        car = make_car(org, **kw)
        Vehicle.objects.filter(pk=car.pk).update(approx_latitude=lat_lng[0], approx_longitude=lat_lng[1])
        return car

    def test_rent_page_gets_nearest_first_then_same_era(self):
        org = make_org(make_user())
        here = self.car(org, BOISE, year=1965)
        far = self.car(org, MIAMI, year=1965)
        near_other_era = self.car(org, NAMPA, year=1930)
        seattle = self.car(org, SEATTLE, year=1990)
        response = self.client.get(f'/api/vehicles/{here.pk}/similar/')
        self.assertEqual(response.status_code, 200)
        ids = [c['id'] for c in response.data]
        self.assertNotIn(here.pk, ids)
        self.assertEqual(ids, [near_other_era.pk, far.pk, seattle.pk])
        self.assertIn('distance_km', response.data[0])

    def test_without_a_visitor_place_the_distance_is_from_this_car_never_from_you(self):
        org = make_org(make_user())
        here = self.car(org, BOISE)
        self.car(org, NAMPA)
        row = self.client.get(f'/api/vehicles/{here.pk}/similar/').data[0]
        self.assertRegex(row['distance_text'], r'^\d+ miles from this car$')

    def test_a_canadian_car_beside_a_us_car_reads_in_the_viewed_cars_unit(self):
        org = make_org(make_user())
        here = self.car(org, BOISE)
        vancouver = self.car(org, (49.28, -123.12))
        Vehicle.objects.filter(pk=vancouver.pk).update(country='CA')
        row = self.client.get(f'/api/vehicles/{here.pk}/similar/').data[0]
        self.assertRegex(row['distance_text'], r'^\d+ miles from this car$')
        row = self.client.get(f'/api/vehicles/{here.pk}/similar/', {'from_lat': 49.2, 'from_lng': -123.1,
                                                                      'country': 'CA'}).data[0]
        self.assertNotIn(' km ', row['distance_text'])

    def test_with_a_visitor_place_the_distance_is_from_the_visitor(self):
        org = make_org(make_user())
        here = self.car(org, BOISE)
        self.car(org, NAMPA)
        row = self.client.get(f'/api/vehicles/{here.pk}/similar/',
                              {'from_lat': SEATTLE[0], 'from_lng': SEATTLE[1]}).data[0]
        # Nampa is about 20 miles from the Boise car but about 400 miles from a visitor in Seattle.
        self.assertRegex(row['distance_text'], r'^\d{3} miles from you$')

    def test_unlisted_car_has_no_similar_page(self):
        org = make_org(make_user())
        car = self.car(org, BOISE)
        Vehicle.objects.filter(pk=car.pk).update(is_active=False)
        self.assertEqual(self.client.get(f'/api/vehicles/{car.pk}/similar/').status_code, 404)

    def test_buy_page_gets_nearest_first(self):
        owner = make_user()
        org = make_org(owner)

        def listing(city, state, year):
            row = SaleListing.objects.create(organization=org, created_by=owner, year=year, make='Ford', model='Mustang',
                                             asking_price='20000', country='US', state=state, city=city,
                                             status='active')
            SaleListingImage.objects.create(listing=row, image=f'sale-listings/{row.id}/a.jpg', position=1)
            return row

        here = listing('Boise', 'ID', 1965)
        far = listing('Miami', 'FL', 1965)
        near = listing('Nampa', 'ID', 1930)
        response = self.client.get(f'/api/sale-listings/{here.pk}/similar/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([c['id'] for c in response.data], [near.pk, far.pk])
