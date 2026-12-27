"""Search words people really type, distance units, and never a dead end."""

from django.test import TestCase
from rest_framework.test import APITestCase

from assets.geo_tasks import locate_vehicle
from assets.search_terms import resolve_place, understand
from marketplace.models import SaleListing, SaleListingImage
from vrcrides.testing import make_car, make_org, make_user


def ids(response):
    return sorted(r['id'] for r in response.data['results'])


class WordsTests(TestCase):
    def test_nicknames_and_typos(self):
        vocab = {'Chevrolet', 'Camaro', 'Volkswagen', 'Cadillac', 'Oldsmobile', 'Mercury', 'Salt Lake City'}
        self.assertEqual(understand('chevy', vocab), ['Chevrolet'])
        self.assertEqual(understand('Chevy camro', vocab), ['Chevrolet', 'Camaro'])
        self.assertEqual(understand('vw', vocab), ['Volkswagen'])
        self.assertEqual(understand('caddy', vocab), ['Cadillac'])
        self.assertEqual(understand('olds', vocab), ['Oldsmobile'])
        self.assertEqual(understand('merc', vocab), ['Mercury'])
        self.assertEqual(understand('Chevrolte', vocab), ['Chevrolet'])
        self.assertEqual(understand('salt lake city', vocab), ['Salt Lake City'])

    def test_places(self):
        self.assertEqual(resolve_place('seatle'), ('Seattle', 'US'))
        self.assertEqual(resolve_place('Toronto'), ('Toronto', 'CA'))
        self.assertEqual(resolve_place('London, ON'), ('London', 'CA'))
        self.assertIsNone(resolve_place('Atlantis'))


class SummaryTests(APITestCase):
    def setUp(self):
        owner = make_user()
        org = make_org(owner)
        ca_org = make_org(make_user(country='CA'), country='CA')
        self.boise_chevy = make_car(org, make='Chevrolet', model='Corvette', city='Boise', transmission='automatic')
        self.boise_caddy = make_car(org, make='Cadillac', model='DeVille', city='Boise', transmission='automatic')
        self.la_mustang = make_car(org, make='Ford', model='Mustang', city='Los Angeles', state='CA',
                                   transmission='manual')
        self.vancouver = make_car(ca_org, make='Ford', model='Thunderbird', city='Vancouver', state='BC',
                                  country='CA')
        self.toronto = make_car(ca_org, make='Mercury', model='Cougar', city='Toronto', state='ON', country='CA')
        for car in (self.boise_chevy, self.boise_caddy, self.la_mustang, self.vancouver, self.toronto):
            locate_vehicle(car.pk)
        self.sale = SaleListing.objects.create(
            organization=org, created_by=owner, year=1977, make='Cadillac', model='DeVille', asking_price='18000',
            vin='1G2FS87K7LN123456', country='US', state='ID', city='Boise', status='active')
        SaleListingImage.objects.create(listing=self.sale, image='sale-listings/1/a.jpg', position=1)

    def summary(self, **params):
        response = self.client.get('/api/search/', params)
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_chevy_finds_chevrolets_in_search_and_as_a_make(self):
        self.assertEqual(ids(self.client.get('/api/vehicles/', {'q': 'chevy'})), [self.boise_chevy.id])
        self.assertEqual(ids(self.client.get('/api/vehicles/', {'make': 'Chevy'})), [self.boise_chevy.id])
        self.assertEqual(ids(self.client.get('/api/vehicles/', {'q': 'chevy corvete'})), [self.boise_chevy.id])
        self.assertEqual(ids(self.client.get('/api/sale-listings/', {'q': 'caddy'})), [self.sale.id])
        self.assertEqual(self.summary(q='chevy')['terms'], ['Chevrolet'])

    def test_counts_for_cities_and_makes(self):
        data = self.summary()
        self.assertEqual(data['total'], 5)
        boise = next(c for c in data['cities'] if c['city'] == 'Boise')
        self.assertEqual((boise['count'], boise['state'], boise['country']), (2, 'ID', 'US'))
        self.assertEqual(data['makes'][0], {'make': 'Ford', 'count': 2})
        # a city choice leaves the make counts for that city only
        makes = {m['make']: m['count'] for m in self.summary(near='Boise')['makes']}
        self.assertEqual(makes, {'Cadillac': 1, 'Chevrolet': 1})

    def test_miles_in_boise_and_kilometres_in_toronto(self):
        boise = self.summary(near='Boise', radius_km='160')
        self.assertEqual((boise['place']['city'], boise['place']['country'], boise['unit']), ('Boise', 'US', 'mi'))
        self.assertEqual(boise['total'], 2)
        toronto = self.summary(near='Toronto', radius_km='160')
        self.assertEqual((toronto['place']['country'], toronto['unit']), ('CA', 'km'))
        self.assertEqual(toronto['total'], 1)
        # the vehicles list finds Toronto without being told the country
        self.assertEqual(ids(self.client.get('/api/vehicles/', {'near': 'Toronto', 'radius_km': '160'})),
                         [self.toronto.id])

    def test_seattle_has_no_cars_so_the_nearest_are_shown_with_distances(self):
        data = self.summary(near='Seattle', radius_km='160')
        self.assertEqual(data['total'], 0)
        self.assertEqual(data['unit'], 'mi')
        nearest = data['help']['nearest']
        self.assertEqual(nearest[0]['id'], self.vancouver.id)
        self.assertAlmostEqual(nearest[0]['distance_km'], 195, delta=15)
        self.assertLess(nearest[0]['distance_km'], nearest[1]['distance_km'])

    def test_mustang_under_buy_points_to_the_one_for_rent(self):
        data = self.summary(mode='buy', q='mustang')
        self.assertEqual(data['total'], 0)
        self.assertEqual(data['help']['other_mode'], {'mode': 'rent', 'count': 1})

    def test_names_the_filter_to_remove(self):
        data = self.summary(near='Boise', transmission='manual')
        self.assertEqual(data['total'], 0)
        self.assertEqual(data['help']['drop'][0]['filter'], 'transmission')
        self.assertEqual(data['help']['drop'][0]['count'], 2)

    def test_buy_search_near_a_place_has_distances(self):
        rows = self.client.get('/api/sale-listings/', {'near': 'Boise', 'radius_km': '50'}).data['results']
        self.assertEqual([r['id'] for r in rows], [self.sale.id])
        self.assertLess(rows[0]['distance_km'], 5)
        self.assertEqual(self.client.get('/api/sale-listings/', {'near': 'Toronto', 'radius_km': '50'}).data['results'], [])
