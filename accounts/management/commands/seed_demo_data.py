"""
Demo catalogue for local and test sites. Never production: it refuses to run there.

Cars, owners and photos come from demo_photos/manifest.json next to this file. The photos are real
photographs under licences that allow commercial use (see PHOTO_CREDITS.md), resized, stripped of
metadata, and with readable plates and faces blurred.

- Several owners across US and Canadian cities. Sam in Boise has two 1977 cars (one also for sale).
- A renter with an approved licence, and an admin.

Idempotent: running it again updates the demo cars in place. Logins use example.com addresses;
the password is printed at the end.
"""

import json
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from assets.models import Vehicle, VehicleImage
from insurance.models import InsurancePolicy
from marketplace.models import SaleListing, SaleListingImage
from organizations.models import Organization, OrganizationMember
from payments.models import OrganizationPaymentSettings
from users.models import DriverLicense, KYCProfile, ReviewStatus

PASSWORD = 'Demo@1977'
CATALOGUE = Path(__file__).resolve().parent / 'demo_photos'

# Pages list the newest cars first. These demo cars have clean photos of one whole car, so they
# are made the newest: in this order for rentals, and for cars for sale. The rest follow.
SHOWCASE_RENTALS = ['1966-volkswagen-beetle', '1966-oldsmobile-toronado', '1983-jeep-wagoneer-limited',
                    '1977-cadillac-coupe-deville', '1967-chevrolet-camaro-ss', '1965-chevrolet-impala-ss']
SHOWCASE_SALES = ['1962-lincoln-continental', '1979-mercury-cougar-xr7', '1977-cadillac-coupe-deville']

# Registration numbers that tests and earlier demo data rely on.
FIXED_REGISTRATION = {
    ('Chevrolet', 1977): 'DEMO-US-1',
    ('Cadillac', 1977): 'DEMO-US-2',
    ('Mercury', 1979): 'DEMO-CA-1',
}


STREETS = ['Maple Street', 'Oak Avenue', 'Cedar Lane', 'Elm Street', 'Willow Road', 'Birch Court', 'Lakeview Drive',
           'Station Road', 'Orchard Way', 'Harbour Street']


# A real ZIP or postal area inside each demo city, with a well-known neighborhood there, so QA shows the car's
# area the way a real listing would (the street address stays made up).
CITY_AREAS = {
    ('US', 'Atlanta'): [('30307', 'Inman Park'), ('30306', 'Virginia-Highland')],
    ('US', 'Austin'): [('78704', 'South Congress'), ('78702', 'East Austin')],
    ('US', 'Boise'): [('83702', 'North End'), ('83706', 'Boise Bench'), ('83712', 'East End')],
    ('US', 'Chicago'): [('60614', 'Lincoln Park'), ('60657', 'Lakeview')],
    ('US', 'Detroit'): [('48207', 'Lafayette Park'), ('48201', 'Midtown')],
    ('US', 'Los Angeles'): [('90026', 'Echo Park'), ('90027', 'Los Feliz'), ('90039', 'Silver Lake')],
    ('US', 'Milwaukee'): [('53202', 'Historic Third Ward'), ('53204', "Walker's Point")],
    ('US', 'Minneapolis'): [('55408', 'Uptown'), ('55414', 'Dinkytown')],
    ('US', 'Nashville'): [('37206', 'East Nashville'), ('37212', 'Hillsboro Village')],
    ('US', 'Palm Springs'): [('92262', 'Movie Colony'), ('92264', 'Deepwell')],
    ('US', 'Phoenix'): [('85018', 'Arcadia'), ('85013', 'Midtown')],
    ('US', 'Salt Lake City'): [('84103', 'The Avenues'), ('84106', 'Sugar House')],
    ('US', 'San Diego'): [('92103', 'Hillcrest'), ('92104', 'North Park')],
    ('CA', 'Halifax'): [('B3H', 'South End'), ('B3K', 'North End')],
    ('CA', 'Toronto'): [('M5V', 'King West'), ('M5R', 'The Annex')],
    ('CA', 'Vancouver'): [('V6K', 'Kitsilano'), ('V5T', 'Mount Pleasant')],
}


def pickup_details(e) -> dict:
    """A made-up street address and short pickup note for a demo car (test data, no real person or place)."""
    n = sum(ord(c) for c in e['slug'])
    street = f"{100 + (n * 7) % 880} {STREETS[n % len(STREETS)]}"
    areas = CITY_AREAS.get((e['country'], e['city']))
    if areas:
        postal, neighborhood = areas[n % len(areas)]
        if e['country'] == 'CA':
            postal = f"{postal} {1 + n % 9}{'ABCEGH'[n % 6]}{1 + (n * 3) % 9}"
    elif e['country'] == 'CA':
        postal, neighborhood = f"M5V {1 + n % 9}{'ABCEGH'[n % 6]}{1 + (n * 3) % 9}", ''
    else:
        postal, neighborhood = f"{83700 + n % 90:05d}", ''
    notes = [
        'Park on the street in front of the house. The keys are handed over in person.',
        'Meet at the driveway on the left. Call when you arrive and the owner comes out.',
        'The car is in the garage at the back. Ring the bell and the owner will show you.',
    ]
    return {'address_line': street, 'postal_code': postal, 'neighborhood': neighborhood,
            'pickup_instructions': notes[n % len(notes)]}


def refuse_reason() -> str | None:
    """Why seeding must not run here, or None. Production is refused even when forced."""
    if getattr(settings, 'ENVIRONMENT', 'production') == 'production':
        return 'Refusing to seed demo data on production (ENVIRONMENT=production).'
    if not settings.DEBUG and os.getenv('ALLOW_DEMO_SEED', '').lower() != 'yes':
        return ('Refusing to seed demo data: DEBUG=False and ALLOW_DEMO_SEED is not "yes". '
                'This creates accounts with known passwords.')
    return None


class Command(BaseCommand):
    help = 'Seed the demo catalogue (test sites only): owners, cars with real photos, cars for sale.'

    def handle(self, *args, **options):
        reason = refuse_reason()
        if reason:
            raise CommandError(reason)
        manifest = json.loads((CATALOGUE / 'manifest.json').read_text(encoding='utf-8'))
        # Internet-facing test sites set their own password (never printed); others use the public one.
        self.password = os.getenv('DEMO_PASSWORD', '') or PASSWORD
        shown = 'set by DEMO_PASSWORD' if self.password != PASSWORD else PASSWORD

        with transaction.atomic():
            admin = self.user('admin@example.com', 'Ada', 'Admin', 'US', admin=True)
            renter = self.user('renter@example.com', 'Riley', 'Driver', 'US')
            self.licence(renter, admin)

            orgs = {}
            for entry in manifest:
                owner = entry['owner']
                if owner['email'] not in orgs:
                    country = owner.get('country') or entry['country']
                    user = self.user(owner['email'], owner['first'], owner['last'], country)
                    garage = owner.get('garage') or f"{owner['first']}'s garage"
                    orgs[owner['email']] = self.verified_org(user, garage, country, admin)

            rentals = 0
            kept = set()
            cars, listings = {}, {}
            for entry in manifest:
                org = orgs[entry['owner']['email']]
                car = None
                if entry.get('rental', True) and entry.get('daily_rate'):
                    car = self.car(org, entry)
                    kept.add(car.pk)
                    cars[entry['slug']] = car
                    rentals += 1
                if entry.get('for_sale'):
                    listings[entry['slug']] = self.listing(org, car, entry)
            self.order_newest(cars, SHOWCASE_RENTALS, Vehicle, 'created_at')
            self.order_newest(listings, SHOWCASE_SALES, SaleListing, 'published_at')

            # Demo cars that are no longer in the catalogue (dropped, or relabelled under a new
            # name) come off the site. Rows are kept for booking history; real cars are untouched.
            Vehicle.objects.filter(
                organization__in=orgs.values(), registration_number__startswith='DEMO-', is_active=True,
            ).exclude(pk__in=kept).update(is_active=False)
            # Demo cars copied into the QA owner's garage stay off the site (never listed twice).
            from accounts.management.commands.seed_qa_accounts import retire_copied_demo_cars

            retire_copied_demo_cars()

        self.stdout.write(self.style.SUCCESS(
            f'Demo data ready: {rentals} cars to rent, {len(orgs)} owners. Logins (password {shown}): '
            'admin@example.com, owner@example.com (Boise, two 1977 cars), owner.ca@example.com (Toronto), '
            'renter@example.com (approved license), plus the other owners in the manifest.'
        ))

    @staticmethod
    def order_newest(objects, showcase, model, field):
        """Showcase items become the newest, in the given order; the rest are a day older."""
        now = timezone.now()
        rest = [slug for slug in objects if slug not in showcase]
        for rank, slug in enumerate([s for s in showcase if s in objects] + rest):
            age = timedelta(minutes=rank) + (timedelta(days=1) if slug in rest else timedelta())
            model.objects.filter(pk=objects[slug].pk).update(**{field: now - age})

    # ---- builders --------------------------------------------------------------
    def user(self, email, first, last, country, admin=False):
        user, created = User.objects.get_or_create(email=email, defaults={
            'first_name': first, 'last_name': last, 'country': country,
            'role': User.Role.ADMIN if admin else User.Role.MEMBER, 'is_staff': admin,
        })
        if created or not user.has_usable_password() or self.password != PASSWORD:
            user.set_password(self.password)
            user.save(update_fields=['password'])
        if user.email_verified_at is None:  # demo accounts can book, list and message at once
            User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
        return user

    def verified_org(self, owner, name, country, admin):
        org, _ = Organization.objects.get_or_create(owner=owner, defaults={'name': name, 'country': country})
        OrganizationMember.objects.get_or_create(user=owner, organization=org,
                                                 defaults={'role': OrganizationMember.Role.OWNER})
        KYCProfile.objects.get_or_create(user=owner, defaults={
            'legal_name': f'{owner.first_name} {owner.last_name}', 'document_type': 'drivers_license',
            'document_number': 'DEMO0000', 'status': ReviewStatus.APPROVED, 'reviewed_by': admin,
            'reviewed_at': timezone.now(),
        })
        Organization.objects.filter(pk=org.pk).update(is_verified=True)
        User.objects.filter(pk=owner.pk).update(is_kyc_verified=True)
        # Demo only: pretend payout onboarding finished. Real payouts need real onboarding.
        OrganizationPaymentSettings.objects.update_or_create(organization=org, defaults={
            'stripe_account_id': f'acct_demo_{org.id}', 'stripe_account_country': country,
            'stripe_payouts_enabled': True, 'stripe_details_submitted': True, 'stripe_charges_enabled': True,
            'stripe_transfers_active': True,
        })
        org.refresh_from_db()
        return org

    def licence(self, renter, admin):
        DriverLicense.objects.get_or_create(user=renter, defaults={
            'legal_name': f'{renter.first_name} {renter.last_name}', 'license_number': 'DEMO1234',
            'issuing_country': 'US', 'issuing_region': 'ID', 'expiry_date': date.today() + timedelta(days=1500),
            'date_of_birth': date(1986, 5, 17), 'status': ReviewStatus.APPROVED, 'reviewed_by': admin,
            'reviewed_at': timezone.now(),
        })

    def car(self, org, e):
        reg = FIXED_REGISTRATION.get((e['make'], e['year']), f"DEMO-{e['slug'][:40].upper()}")
        policy = e.get('cancellation_policy') or Vehicle.CancellationPolicy.FLEXIBLE
        if policy not in Vehicle.CancellationPolicy.values:
            raise CommandError(f"{e['slug']}: unknown cancellation policy {policy!r}")
        fields = {
            'organization': org, 'name': '', 'year': e['year'], 'make': e['make'], 'model': e['model'],
            'trim': e.get('trim') or '', 'country': e['country'], 'state': e['region'], 'city': e['city'],
            'daily_rate': Decimal(str(e['daily_rate'])),
            'weekend_rate': Decimal(str(e['weekend_rate'])) if e.get('weekend_rate') else None,
            'cancellation_policy': policy,
            'instant_book': bool(e.get('instant_book')), 'description': e['description'],
            'drive_mode': Vehicle.DriveMode.SELF_DRIVE, 'capacity': e.get('seats') or 2, 'min_days': 1,
            'security_deposit': Decimal(str(e.get('deposit', 500))), 'mileage': e['mileage'],
            'is_active': True,
            **pickup_details(e),
        }
        if e.get('transmission') in Vehicle.Transmission.values:
            fields['transmission'] = e['transmission']
        car, _ = Vehicle.objects.update_or_create(registration_number=reg, defaults=fields)
        from assets.geo_tasks import locate_vehicle

        locate_vehicle(car.pk)  # approximate map position (city centre)
        self.photos(car.images, VehicleImage, {'vehicle': car}, e)
        today = timezone.now().date()
        InsurancePolicy.objects.get_or_create(vehicle=car, defaults={
            'organization': org, 'policy_number': f'DEMO-POL-{reg}', 'provider_name': 'Demo Classic Insurance',
            'coverage_amount': Decimal('250000'), 'active_from': today - timedelta(days=30),
            'active_to': today + timedelta(days=335), 'status': InsurancePolicy.Status.VERIFIED,
        })
        return car

    def listing(self, org, vehicle, e):
        sale = e['for_sale']
        trim = f" {e['trim']}" if e.get('trim') else ''
        title = sale.get('title') or f"{e['year']} {e['make']} {e['model']}{trim}"
        description = sale.get('description') or e['description']
        transmission = Vehicle.Transmission(e['transmission']).label if e.get('transmission') in ('manual', 'automatic') else ''
        # One mileage per car, the same whether it is rented or sold.
        details = {'mileage': e['mileage'], 'transmission': transmission,
                   'distance_unit': 'km' if e['country'] == 'CA' else 'mi'}
        # A car whose demo details changed (e.g. a corrected year or model) keeps its one open listing.
        open_states = [SaleListing.Status.DRAFT, SaleListing.Status.ACTIVE, SaleListing.Status.UNDER_OFFER]
        renamed = (SaleListing.objects.filter(organization=org, vehicle=vehicle, status__in=open_states)
                   .exclude(title=title).first()) if vehicle else None
        if renamed:
            SaleListing.objects.filter(pk=renamed.pk).update(
                title=title, year=e['year'], make=e['make'], model=e['model'],
                vin=f"DEMO{e['year']}{sale.get('vin_last4') or '0000'}")
        listing, created = SaleListing.objects.get_or_create(organization=org, title=title, defaults={
            'vehicle': vehicle, 'year': e['year'], 'make': e['make'], 'model': e['model'],
            'country': e['country'], 'state': e['region'], 'city': e['city'],
            'asking_price': Decimal(str(sale['asking_price'])), 'negotiable': True,
            'vin': f"DEMO{e['year']}{sale.get('vin_last4') or '0000'}",
            'title_status': SaleListing.TitleStatus.CLEAN, 'description': description,
            'status': SaleListing.Status.ACTIVE, 'published_at': timezone.now(), **details,
        })
        if not created:  # keep the demo text, price and details current; leave the status (offers) alone
            SaleListing.objects.filter(pk=listing.pk).update(
                description=description, asking_price=Decimal(str(sale['asking_price'])), **details)
        self.photos(listing.images, SaleListingImage, {'listing': listing}, e)
        return listing

    def photos(self, related, model, owner_kwargs, e):
        """Set the listing's photos from the manifest. Keeps the stored files when they already match,
        so addresses that pages have cached keep working; replaces them otherwise (e.g. old generated ones).
        Stored files get random names on upload, so they are compared by order and size."""
        sources = [CATALOGUE / e['slug'] / Path(p['file']).name for p in e['photos']]
        current = list(related.order_by('position'))

        def stored_size(img):
            try:
                return img.image.size
            except (FileNotFoundError, OSError, ValueError):
                return None

        if [stored_size(i) for i in current] == [src.stat().st_size for src in sources]:
            return
        for old in current:
            old.image.delete(save=False)
            old.delete()
        for position, src in enumerate(sources, start=1):
            image = model(position=position, **owner_kwargs)
            image.image.save(f"{e['slug']}-{src.name}", ContentFile(src.read_bytes()), save=True)
