"""Load-test catalogue: many made-up cars for speed checks, in a separate database only.

    DB_NAME=vrcrides_loadtest python manage.py migrate
    DB_NAME=vrcrides_loadtest python manage.py seed_demo_data        # demo owners and photos first (or copy a dev database)
    DB_NAME=vrcrides_loadtest python manage.py seed_load_test --cars 1000

Refuses unless the database name contains "loadtest" (or "e2e", for the browser tests). Photos are not copied: each made-up car points at
the demo cars' stored photos, so the run adds rows, not files.
"""
import random
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from assets.models import Vehicle, VehicleImage
from marketplace.models import SaleListing, SaleListingImage
from vrcrides import places
from vrcrides.geo import era_for_year

MODELS = [
    ('Chevrolet', 'Impala', 1958, 1985), ('Chevrolet', 'Camaro', 1967, 2000), ('Chevrolet', 'Corvette', 1953, 2000),
    ('Chevrolet', 'Bel Air', 1950, 1975), ('Chevrolet', 'Chevelle', 1964, 1977), ('Ford', 'Mustang', 1964, 2000),
    ('Ford', 'Thunderbird', 1955, 1997), ('Ford', 'Falcon', 1960, 1970), ('Ford', 'Bronco', 1966, 1996),
    ('Ford', 'Model A', 1927, 1931), ('Dodge', 'Charger', 1966, 1978), ('Dodge', 'Dart', 1960, 1976),
    ('Plymouth', 'Barracuda', 1964, 1974), ('Pontiac', 'GTO', 1964, 1974), ('Pontiac', 'Firebird', 1967, 2000),
    ('Buick', 'Riviera', 1963, 1993), ('Buick', 'Skylark', 1953, 1972), ('Cadillac', 'Eldorado', 1953, 1990),
    ('Cadillac', 'DeVille', 1959, 1993), ('Lincoln', 'Continental', 1939, 1980), ('Oldsmobile', 'Cutlass', 1961, 1990),
    ('Mercury', 'Cougar', 1967, 1980), ('Jeep', 'Wagoneer', 1963, 1991), ('Jeep', 'CJ-5', 1955, 1983),
    ('Volkswagen', 'Beetle', 1950, 1979), ('Volkswagen', 'Bus', 1950, 1979), ('Porsche', '911', 1965, 1998),
    ('Mercedes-Benz', 'SL', 1955, 1995), ('Jaguar', 'E-Type', 1961, 1974), ('Toyota', 'Land Cruiser', 1960, 1997),
    ('Datsun', '240Z', 1969, 1973), ('BMW', '2002', 1968, 1976), ('MG', 'MGB', 1962, 1980),
    ('Triumph', 'TR6', 1968, 1976), ('Alfa Romeo', 'Spider', 1966, 1993), ('Ford', 'Deluxe', 1935, 1948),
]


class Command(BaseCommand):
    help = 'Add many made-up cars to a load-test database (name must contain "loadtest").'

    def add_arguments(self, parser):
        parser.add_argument('--cars', type=int, default=1000)
        parser.add_argument('--sales', type=int, default=200)
        parser.add_argument('--seed', type=int, default=1977)

    def handle(self, *args, **opts):
        name = connection.settings_dict['NAME']
        if not any(word in name for word in ('loadtest', 'e2e')) or getattr(settings, 'ENVIRONMENT', 'production') == 'production':
            raise CommandError(f'Refusing: database {name!r} is not a load-test or e2e database.')
        demo_orgs = list({v.organization for v in Vehicle.objects.filter(registration_number__startswith='DEMO-')
                          .select_related('organization')})
        photo_sets = [list(v.images.order_by('position').values_list('image', flat=True))
                      for v in Vehicle.objects.filter(registration_number__startswith='DEMO-')]
        photo_sets = [s for s in photo_sets if s]
        if not demo_orgs or not photo_sets:
            raise CommandError('Run seed_demo_data in this database first (owners and photos).')
        rnd = random.Random(opts['seed'])
        towns = places.data().towns[:400]  # the biggest towns in the US and Canada

        with transaction.atomic():
            Vehicle.objects.filter(registration_number__startswith='LOAD-').delete()
            SaleListing.objects.filter(title__startswith='[load] ').delete()
            cars, images = [], []
            now = timezone.now()
            for i in range(opts['cars']):
                make, model, y0, y1 = rnd.choice(MODELS)
                town = rnd.choice(towns)
                year = rnd.randint(y0, y1)
                cars.append(Vehicle(
                    organization=rnd.choice(demo_orgs), name='', year=year, make=make, model=model,
                    country=town.country, state=town.state, city=town.name,
                    daily_rate=Decimal(rnd.randrange(90, 600, 5)), cancellation_policy=rnd.choice(['flexible', 'strict']),
                    instant_book=rnd.random() < 0.4, description=f'Made-up car number {i + 1} for speed tests.',
                    drive_mode=Vehicle.DriveMode.SELF_DRIVE, capacity=rnd.choice([2, 4, 5, 6]), min_days=1,
                    security_deposit=Decimal(rnd.choice([0, 250, 500, 1000])), mileage=rnd.randrange(8000, 190000, 500),
                    transmission=rnd.choice(['manual', 'automatic']), is_active=True,
                    registration_number=f'LOAD-{i + 1:05d}', approx_latitude=round(Decimal(town.lat), 2),
                    approx_longitude=round(Decimal(town.lng), 2), location_key=f'{town.name}, {town.state}',
                    created_at=now - timedelta(minutes=10 + i),
                ))
            cars = Vehicle.objects.bulk_create(cars, batch_size=500)
            for car in cars:
                for pos, img in enumerate(rnd.choice(photo_sets), start=1):
                    images.append(VehicleImage(vehicle=car, image=img, position=pos))
            VehicleImage.objects.bulk_create(images, batch_size=1000)

            sale_photo_sets = [list(s.images.order_by('position').values_list('image', flat=True))
                               for s in SaleListing.objects.exclude(title__startswith='[load] ')]
            sale_photo_sets = [s for s in sale_photo_sets if s] or photo_sets
            listings, simgs = [], []
            for i in range(opts['sales']):
                make, model, y0, y1 = rnd.choice(MODELS)
                town = rnd.choice(towns)
                year = rnd.randint(y0, y1)
                org = rnd.choice(demo_orgs)
                listings.append(SaleListing(
                    organization=org, created_by=org.owner, title=f'[load] {year} {make} {model}', year=year,
                    make=make, model=model, era=era_for_year(year), mileage=rnd.randrange(8000, 190000, 500),
                    distance_unit='km' if town.country == 'CA' else 'mi', transmission=rnd.choice(['Manual', 'Automatic']),
                    country=town.country, state=town.state, city=town.name,
                    asking_price=Decimal(rnd.randrange(9000, 160000, 500)), currency='CAD' if town.country == 'CA' else 'USD',
                    description=f'Made-up listing number {i + 1} for speed tests.', status=SaleListing.Status.ACTIVE,
                    published_at=now - timedelta(minutes=10 + i),
                ))
            listings = SaleListing.objects.bulk_create(listings, batch_size=500)
            for listing in listings:
                for pos, img in enumerate(rnd.choice(sale_photo_sets), start=1):
                    simgs.append(SaleListingImage(listing=listing, image=img, position=pos))
            SaleListingImage.objects.bulk_create(simgs, batch_size=1000)
        self.stdout.write(self.style.SUCCESS(
            f'Load test data: {len(cars)} cars to rent, {len(listings)} for sale, in {name}.'))
