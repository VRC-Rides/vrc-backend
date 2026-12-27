"""Demo catalogue: test sites only, never production; believable cars with real photos."""
import os
import shutil
import tempfile
from collections import Counter
from decimal import Decimal
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from accounts.models import User
from assets.models import Vehicle, VehicleImage
from marketplace.models import SaleListing, SaleListingImage


class SeedRefusesProductionTests(TestCase):
    @override_settings(DEBUG=True, ENVIRONMENT='production')
    def test_refuses_on_production_even_when_forced(self):
        with patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            with self.assertRaises(CommandError):
                call_command('seed_demo_data', verbosity=0)
        self.assertFalse(User.objects.filter(email__endswith='@example.com').exists())
        self.assertFalse(Vehicle.objects.exists())

    @override_settings(DEBUG=False, ENVIRONMENT='staging')
    def test_refuses_without_debug_unless_allowed(self):
        with patch.dict(os.environ, {'ALLOW_DEMO_SEED': ''}):
            with self.assertRaises(CommandError):
                call_command('seed_demo_data', verbosity=0)


class SeedCatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.tmp = tempfile.mkdtemp(prefix='vrc-seed-')
        with override_settings(MEDIA_ROOT=cls.tmp, ENVIRONMENT='development'), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', verbosity=0)
            cls.first_photos = sorted(VehicleImage.objects.values_list('pk', 'image'))
            call_command('seed_demo_data', verbosity=0)  # idempotent

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.tmp, True)

    def test_at_least_sixteen_cars_in_us_and_canadian_cities(self):
        cars = Vehicle.objects.filter(is_active=True)
        self.assertGreaterEqual(cars.count(), 16)
        self.assertEqual(set(cars.values_list('country', flat=True)), {'US', 'CA'})
        self.assertGreaterEqual(len(set(cars.values_list('city', flat=True))), 10)

    def test_several_owners_and_one_has_two_1977_cars(self):
        owners = Counter(Vehicle.objects.values_list('organization__owner__email', flat=True))
        self.assertGreaterEqual(len(owners), 6)
        sam = Vehicle.objects.filter(organization__owner__email='owner@example.com')
        self.assertEqual(sorted(sam.filter(year=1977).values_list('make', flat=True)), ['Cadillac', 'Chevrolet'])

    def test_every_listing_has_several_real_photos(self):
        for car in Vehicle.objects.all():
            names = list(car.images.values_list('image', flat=True))
            self.assertGreaterEqual(len(names), 3, car)
            self.assertTrue(all(n.endswith('.webp') for n in names), (car, names))
        for listing in SaleListing.objects.all():
            self.assertGreaterEqual(listing.images.count(), 3, listing)
        # No generated solid-colour images anywhere.
        self.assertFalse(VehicleImage.objects.filter(image__endswith='.png').exists())
        self.assertFalse(SaleListingImage.objects.filter(image__endswith='.png').exists())

    def test_descriptions_and_prices_are_filled_in(self):
        for car in Vehicle.objects.all():
            self.assertGreater(len(car.description), 80, car)
            self.assertTrue(car.daily_rate and car.daily_rate >= 100, car)
        self.assertGreaterEqual(SaleListing.objects.filter(status=SaleListing.Status.ACTIVE).count(), 3)

    def test_each_car_has_its_own_mileage_and_the_same_one_for_rent_and_sale(self):
        rentals = Vehicle.objects.filter(registration_number__startswith='DEMO')
        miles = [car.mileage for car in rentals]
        self.assertTrue(all(m and m > 1000 for m in miles), miles)
        self.assertGreaterEqual(len(set(miles)), len(miles) - 1, miles)
        for listing in SaleListing.objects.exclude(vehicle=None):
            self.assertEqual(listing.mileage, listing.vehicle.mileage, listing)

    def test_cars_for_sale_give_mileage_and_transmission(self):
        for listing in SaleListing.objects.filter(status=SaleListing.Status.ACTIVE):
            self.assertTrue(listing.mileage and listing.mileage > 1000, listing)
            self.assertIn(listing.transmission, ('Automatic', 'Manual'), listing)
            self.assertEqual(listing.distance_unit, 'km' if listing.country == 'CA' else 'mi', listing)

    def test_newest_first_puts_the_clean_single_car_photos_on_top(self):
        """The home page shows the newest cars with photos; the demo's newest have clean photos."""
        newest = [f'{v.year} {v.make} {v.model}' for v in
                  Vehicle.objects.filter(is_active=True).order_by('-created_at')[:3]]
        self.assertEqual(newest, ['1966 Volkswagen Beetle', '1966 Oldsmobile Toronado', '1983 Jeep Wagoneer'])
        for_sale = [f'{s.year} {s.make}' for s in
                    SaleListing.objects.filter(status=SaleListing.Status.ACTIVE).order_by('-published_at')]
        self.assertEqual(for_sale[:3], ['1962 Lincoln', '1979 Mercury', '1977 Cadillac'])

    def test_weekend_rates_are_a_believable_step_above_weekdays(self):
        # Weekends cost roughly 10-25% more than weekdays, never double.
        cars = Vehicle.objects.filter(daily_rate__isnull=False, weekend_rate__isnull=False)
        self.assertGreaterEqual(cars.count(), 16)
        for car in cars:
            ratio = car.weekend_rate / car.daily_rate
            self.assertGreaterEqual(ratio, Decimal('1.10'), car)
            self.assertLessEqual(ratio, Decimal('1.25'), car)

    def test_every_car_uses_a_cancellation_policy_the_platform_knows(self):
        # Refunds are computed from this value; an unknown one would break cancellations.
        allowed = set(Vehicle.CancellationPolicy.values)
        for car in Vehicle.objects.all():
            self.assertIn(car.cancellation_policy, allowed, car)
            car.full_clean(validate_unique=False, exclude=['location'])  # every field the model checks

    def test_photo_sources_name_the_same_year_as_the_listing(self):
        # A "1977" listing must not show a file called "1975 ..." (the Bronco mix-up).
        import json
        import re
        from urllib.parse import unquote

        from accounts.management.commands.seed_demo_data import CATALOGUE

        for entry in json.loads((CATALOGUE / 'manifest.json').read_text(encoding='utf-8')):
            for photo in entry['photos']:
                name = unquote(photo['source_url'].split('File:')[-1]).replace('_', ' ')
                years = {int(y) for y in re.findall(r'(?<!\d)(19[5-9]\d)(?!\d)', name)}
                short = re.match(r'(\d\d) [A-Z]', name)
                if short:
                    years.add(1900 + int(short.group(1)))
                # Dates such as 08-27-2023 are not model years; keep only plausible car years.
                years = {y for y in years if y <= 1999}
                if years:
                    self.assertEqual(years, {entry['year']}, (entry['slug'], name))

    def test_a_renamed_demo_car_keeps_its_single_open_listing(self):
        # Seeding an older database after a demo car's year or model was corrected must not
        # try to open a second listing for the same car.
        listing = SaleListing.objects.get(vehicle__registration_number='DEMO-US-2')
        SaleListing.objects.filter(pk=listing.pk).update(title='1977 Ford Bronco Ranger', make='Ford', model='Bronco')
        with override_settings(MEDIA_ROOT=self.tmp, ENVIRONMENT='development'), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', verbosity=0)
        listing.refresh_from_db()
        self.assertEqual((listing.make, listing.model), ('Cadillac', 'DeVille'))
        self.assertEqual(SaleListing.objects.filter(vehicle=listing.vehicle).count(), 1)

    def test_demo_cars_no_longer_in_the_catalogue_are_taken_off_the_site(self):
        # A demo car whose listing was relabelled (new slug) or dropped must not stay live
        # next to its replacement. Cars that are not demo cars are never touched.
        current = Vehicle.objects.filter(is_active=True).first()
        stale = Vehicle.objects.create(
            organization=current.organization, registration_number='DEMO-1957-CHEVROLET-BEL-AIR',
            year=1957, make='Chevrolet', model='Bel Air', country='US', state='TN', city='Nashville',
            daily_rate=Decimal('230'), is_active=True,
        )
        real = Vehicle.objects.create(
            organization=current.organization, registration_number='ABC-123',
            year=1970, make='Ford', model='Torino', country='US', state='TN', city='Nashville',
            daily_rate=Decimal('200'), is_active=True,
        )
        with override_settings(MEDIA_ROOT=self.tmp, ENVIRONMENT='development'), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', verbosity=0)
        stale.refresh_from_db()
        real.refresh_from_db()
        self.assertFalse(stale.is_active)
        self.assertTrue(real.is_active)
        self.assertTrue(Vehicle.objects.filter(registration_number=current.registration_number, is_active=True).exists())

    def test_seeding_again_keeps_the_same_photo_files(self):
        # Pages cache photo addresses; replacing files on every run would break them.
        self.assertEqual(sorted(VehicleImage.objects.values_list('pk', 'image')), self.first_photos)


class SeedDemoPasswordTests(TestCase):
    """Internet-facing test sites set their own demo password; it is never printed."""

    def seed(self, env):
        from io import StringIO
        out = StringIO()
        tmp = tempfile.mkdtemp(prefix='vrc-seed-pw-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with override_settings(MEDIA_ROOT=tmp, ENVIRONMENT='staging', DEBUG=False), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes', **env}):
            call_command('seed_demo_data', stdout=out)
        return out.getvalue()

    def test_demo_password_from_the_environment_replaces_the_public_one(self):
        self.seed({'DEMO_PASSWORD': ''})
        printed = self.seed({'DEMO_PASSWORD': 'Staging-only-9f3k'})
        for email in ('admin@example.com', 'renter@example.com', 'owner@example.com'):
            user = User.objects.get(email=email)
            self.assertTrue(user.check_password('Staging-only-9f3k'), email)
            self.assertFalse(user.check_password('Demo@1977'), email)
        self.assertNotIn('Staging-only-9f3k', printed)
        self.assertNotIn('Demo@1977', printed)

    def test_without_it_the_public_demo_password_is_used(self):
        self.seed({'DEMO_PASSWORD': ''})
        self.assertTrue(User.objects.get(email='renter@example.com').check_password('Demo@1977'))
