"""Every demo car has a made-up street address and pickup instructions, so a confirmed trip shows a pickup."""
from django.core.management import call_command
from django.test import TestCase, override_settings

from assets.models import Vehicle


@override_settings(ENVIRONMENT='staging', DEBUG=True)
class DemoCarAddressTests(TestCase):
    def test_seeded_cars_have_an_address_and_pickup_instructions(self):
        call_command('seed_demo_data', verbosity=0)
        cars = Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True)
        self.assertTrue(cars.exists())
        for car in cars:
            self.assertTrue(car.address_line.strip(), f'{car.registration_number} has no address')
            self.assertTrue(car.postal_code.strip(), f'{car.registration_number} has no postal code')
            self.assertTrue(car.pickup_instructions.strip(), f'{car.registration_number} has no instructions')
