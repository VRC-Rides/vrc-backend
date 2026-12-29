"""One distance unit per car page: the country of the car being viewed, not of the visitor."""

from rest_framework.test import APITestCase

from assets.models import Vehicle
from vrcrides.testing import make_car, make_org, make_user

BOISE = (43.6150, -116.2023)
VANCOUVER = (49.2827, -123.1207)


class CarPageUnitTests(APITestCase):
    def car(self, country, point):
        org = make_org(make_user(country=country), country=country)
        car = make_car(org, country=country)
        Vehicle.objects.filter(pk=car.pk).update(approx_latitude=point[0], approx_longitude=point[1])
        return car

    def test_us_car_viewed_from_canada_reads_miles(self):
        car = self.car('US', BOISE)
        data = self.client.get(f'/api/vehicles/{car.pk}/', {'from_lat': VANCOUVER[0], 'from_lng': VANCOUVER[1]}).data
        self.assertRegex(data['distance_text'], r'miles? from you$')
        self.assertNotIn('km', data['distance_text'])

    def test_canadian_car_viewed_from_the_us_reads_km(self):
        car = self.car('CA', VANCOUVER)
        data = self.client.get(f'/api/vehicles/{car.pk}/', {'from_lat': BOISE[0], 'from_lng': BOISE[1]}).data
        self.assertRegex(data['distance_text'], r' km from you$')
