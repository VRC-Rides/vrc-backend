"""One era definition everywhere, choices built from the cars listed (with counts), proper make names."""

from rest_framework.test import APITestCase

from marketplace.models import SaleListing, SaleListingImage
from vrcrides.geo import ERAS, era_for_year
from vrcrides.testing import make_car, make_org, make_user


def ids(response):
    return sorted(r['id'] for r in response.data['results'])


class EraTests(APITestCase):
    def test_one_definition(self):
        self.assertEqual([(e['code'], e['year_min'], e['year_max']) for e in ERAS],
                         [('vintage', None, 1945), ('classic', 1946, 1979), ('retro', 1980, 2000),
                          ('modern', 2001, None)])
        self.assertEqual([era_for_year(y) for y in (1945, 1946, 1957, 1979, 1980, 2000, 2001)],
                         ['vintage', 'classic', 'classic', 'classic', 'retro', 'retro', 'modern'])

    def test_a_1957_car_is_found_under_classic_for_rent_and_for_sale(self):
        owner = make_user()
        org = make_org(owner)
        bel_air = make_car(org, year=1957, model='Bel Air')
        make_car(org, year=1940, make='Ford', model='Deluxe')
        self.assertEqual(ids(self.client.get('/api/vehicles/', {'era': 'classic'})), [bel_air.id])
        sale = SaleListing.objects.create(
            organization=org, created_by=owner, year=1957, make='Chevrolet', model='Bel Air', asking_price='42000',
            vin='VC57S123456', country='US', state='ID', city='Boise', status='active')
        SaleListingImage.objects.create(listing=sale, image='sale-listings/1/a.jpg', position=1)
        self.assertEqual([r['id'] for r in self.client.get('/api/sale-listings/', {'era': 'classic'}).data['results']],
                         [sale.id])

    def test_regions_lists_the_eras_with_their_years(self):
        eras = self.client.get('/api/meta/regions/').data['eras']
        self.assertEqual(eras[1], {'code': 'classic', 'label': 'Classic', 'years': '1946 to 1979',
                                   'year_min': 1946, 'year_max': 1979})


class ChoiceTests(APITestCase):
    def setUp(self):
        owner = make_user()
        org = make_org(owner)
        for year, rate, gear in ((1957, '120', 'manual'), (1959, '140', 'automatic'), (1966, '180', 'automatic'),
                                 (1967, '210', 'automatic'), (1977, '260', 'manual'), (1987, '320', 'automatic')):
            make_car(org, year=year, daily_rate=rate, transmission=gear)

    def facets(self, **params):
        response = self.client.get('/api/search/', params)
        self.assertEqual(response.status_code, 200)
        return response.data['facets']

    def test_era_choices_have_counts_and_hide_empty_eras(self):
        era = self.facets()['era']
        self.assertEqual([(e['code'], e['years'], e['count']) for e in era],
                         [('classic', '1946 to 1979', 5), ('retro', '1980 to 2000', 1)])

    def test_year_choices_are_the_decades_listed(self):
        year = self.facets()['year']
        self.assertEqual([(y['label'], y['year_min'], y['year_max'], y['count']) for y in year],
                         [('1950s', 1950, 1959, 2), ('1960s', 1960, 1969, 2), ('1970s', 1970, 1979, 1),
                          ('1980s', 1980, 1989, 1)])

    def test_transmission_choices_have_counts(self):
        self.assertEqual(self.facets()['transmission'], [{'value': 'automatic', 'label': 'Automatic', 'count': 4},
                                                          {'value': 'manual', 'label': 'Manual', 'count': 2}])

    def test_price_choices_come_from_the_cars_and_match_the_filter(self):
        price = self.facets()['price']
        self.assertTrue(2 <= len(price) <= 3, price)
        for choice in price:
            self.assertGreater(choice['count'], 0, choice)
            params = {k: choice[k] for k in ('price_min', 'price_max') if choice.get(k)}
            self.assertEqual(self.client.get('/api/vehicles/', params).data['count'], choice['count'], choice)
        self.assertTrue(price[0]['label'].startswith('Under $'), price)
        self.assertTrue(price[-1]['label'].endswith(' and up'), price)

    def test_price_bands_do_not_overlap_so_counts_add_up(self):
        org = make_org(make_user())
        for rate in ('225', '250', '250'):  # prices right on the band edges
            make_car(org, daily_rate=rate)
        price = self.facets()['price']
        self.assertEqual(sum(c['count'] for c in price), 9, price)

    def test_choices_follow_the_other_filters_but_not_their_own(self):
        facets = self.facets(transmission='manual', era='classic')
        self.assertEqual([(e['code'], e['count']) for e in facets['era']], [('classic', 2)])
        self.assertEqual([(t['value'], t['count']) for t in facets['transmission']],
                         [('automatic', 3), ('manual', 2)])

    def test_no_cars_no_price_choices(self):
        self.assertEqual(self.facets(make='Packard')['price'], [])


class MakeNameTests(APITestCase):
    def test_typed_makes_are_shown_by_their_proper_names(self):
        org = make_org(make_user())
        make_car(org, make='Chevrolet')
        self.assertEqual(self.client.get('/api/search/', {'make': 'chevy'}).data['make_label'], 'Chevrolet')
        self.assertEqual(self.client.get('/api/search/', {'make': 'ferrari'}).data['make_label'], 'Ferrari')
        self.assertIsNone(self.client.get('/api/search/').data['make_label'])
        self.assertEqual(self.client.get('/api/search/', {'make': 'chevy impala'}).data['make_label'],
                         'Chevrolet Impala')

    def test_typed_q_gets_a_proper_label(self):
        org = make_org(make_user())
        make_car(org, make='Chevrolet')
        get = lambda q: self.client.get('/api/search/', {'q': q}).data['q_label']  # noqa: E731
        self.assertEqual(get('chevy impala'), 'Chevrolet Impala')
        self.assertEqual(get('ferrari'), 'Ferrari')
        self.assertEqual(get('gt500'), 'gt500')
        self.assertIsNone(self.client.get('/api/search/').data['q_label'])
        self.assertEqual(self.client.get('/api/search/', {'q': 'chevy impala', 'mode': 'buy'}).data['q_label'],
                         'Chevrolet Impala')

    def test_a_make_typed_in_lower_case_is_stored_properly(self):
        owner = make_user()
        org = make_org(owner)
        self.assertEqual(make_car(org, make='ferrari').make, 'Ferrari')
        self.assertEqual(make_car(org, make='chevy').make, 'Chevrolet')
        self.assertEqual(make_car(org, make='Tucker').make, 'Tucker')
        sale = SaleListing.objects.create(
            organization=org, created_by=owner, year=1966, make='alfa romeo', model='Giulia', asking_price='30000',
            vin='AR66S123456', country='US', state='ID', city='Boise')
        self.assertEqual(sale.make, 'Alfa Romeo')
