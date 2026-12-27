"""Demo cars never appear on a live site: accounts on example.com (the demo seed) are hidden in production."""
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import TestCase, override_settings

from assets.listing import publicly_listed
from marketplace.models import SaleListing
from marketplace.search import public_listings
from vrcrides.testing import make_car, make_org, make_user


class DemoCarsOnLiveSiteTests(TestCase):
    def setUp(self):
        demo_owner = make_user('owner@example.com')
        self.demo_car = make_car(make_org(demo_owner))
        real_owner = make_user('sam@realgarage.test')
        self.real_car = make_car(make_org(real_owner))
        self.demo_sale = SaleListing.objects.create(
            organization=self.demo_car.organization, created_by=demo_owner, year=1969, make='Dodge',
            model='Charger', asking_price=Decimal('30000'), status=SaleListing.Status.ACTIVE)
        self.real_sale = SaleListing.objects.create(
            organization=self.real_car.organization, created_by=real_owner, year=1970, make='Ford',
            model='Mustang', asking_price=Decimal('40000'), status=SaleListing.Status.ACTIVE)

    @override_settings(ENVIRONMENT='production')
    def test_production_hides_demo_cars_and_listings(self):
        self.assertEqual(list(publicly_listed().values_list('pk', flat=True)), [self.real_car.pk])
        self.assertEqual(list(public_listings().values_list('pk', flat=True)), [self.real_sale.pk])

    @override_settings(ENVIRONMENT='staging')
    def test_test_sites_still_show_demo_cars(self):
        self.assertEqual(set(publicly_listed().values_list('pk', flat=True)), {self.real_car.pk, self.demo_car.pk})
        self.assertEqual(set(public_listings().values_list('pk', flat=True)), {self.real_sale.pk, self.demo_sale.pk})

    @override_settings(ENVIRONMENT='production')
    def test_release_check_fails_in_production_while_demo_accounts_exist(self):
        # The migrate step runs system checks on every release, so this stops a release.
        with self.assertRaises(SystemCheckError) as ctx:
            call_command('check', '--database', 'default')
        self.assertIn('vrcrides.E101', str(ctx.exception))

    @override_settings(ENVIRONMENT='staging')
    def test_release_check_passes_on_test_sites(self):
        call_command('check', '--database', 'default')
