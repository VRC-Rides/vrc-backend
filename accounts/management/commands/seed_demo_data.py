"""
Demo data for local and QA environments (never production): the brief's scenario.

- An owner in Boise, Idaho with two 1977 cars listed at their own prices, one of
  them also for sale.
- An owner in Toronto with a Canadian car (CAD) and a car for sale.
- A renter with an approved licence, and an admin.

Everything is idempotent (safe to run again). Logins use example.com addresses;
passwords are printed at the end. Photos are tiny generated PNGs.
"""

import os
import struct
import zlib
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from assets.models import Vehicle, VehicleImage
from insurance.models import InsurancePolicy
from marketplace.models import SaleListing, SaleListingImage
from organizations.models import Organization, OrganizationMember
from payments.models import OrganizationPaymentSettings
from users.models import DriverLicense, KYCProfile, ReviewStatus

PASSWORD = 'Demo@1977'


def tiny_png(rgb: tuple[int, int, int], width: int = 64, height: int = 40) -> bytes:
    """A small solid-colour PNG (about 100 bytes), so seed data costs no disk."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    row = b'\x00' + bytes(rgb) * width
    raw = zlib.compress(row * height, 9)
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', raw) + chunk(b'IEND', b'')


class Command(BaseCommand):
    help = 'Seed idempotent demo data (two 1977 cars, a Canadian car, sale listings) for local/QA use.'

    def handle(self, *args, **options):
        # Known passwords: block on anything that is not explicitly a dev/QA environment.
        if not settings.DEBUG and os.getenv('ALLOW_DEMO_SEED', '').lower() != 'yes':
            raise CommandError(
                'Refusing to seed demo data: DEBUG=False and ALLOW_DEMO_SEED is not "yes". '
                'This creates accounts with known passwords. Never run it on production.'
            )

        admin = self.user('admin@example.com', 'Ada', 'Admin', 'US', admin=True)
        owner = self.user('owner@example.com', 'Sam', 'Collector', 'US')
        canadian = self.user('owner.ca@example.com', 'Lee', 'Tremblay', 'CA')
        renter = self.user('renter@example.com', 'Riley', 'Driver', 'US')

        us_org = self.verified_org(owner, 'Sam’s 1977 Garage', 'US', admin)
        ca_org = self.verified_org(canadian, 'Toronto Classics', 'CA', admin)
        self.licence(renter, admin)

        corvette = self.car(us_org, 'DEMO-US-1', year=1977, make='Chevrolet', model='Corvette', trim='Stingray',
                            state='ID', city='Boise', rate='250', weekend='290', policy='flexible', instant=True,
                            colour=(160, 30, 30), description='Numbers-matching L48 V8, T-tops, original paint.', seats=2)
        bronco = self.car(us_org, 'DEMO-US-2', year=1977, make='Ford', model='Bronco', trim='Ranger',
                          state='ID', city='Boise', rate='180', weekend=None, policy='strict', instant=False,
                          colour=(40, 90, 60), description='Last year of the first generation. 302 V8, 4x4.', seats=5)
        self.car(ca_org, 'DEMO-CA-1', year=1979, make='Mercury', model='Cougar', trim='XR-7', state='ON',
                 city='Toronto', rate='300', weekend=None, policy='flexible', instant=True, colour=(30, 50, 120),
                 description='Two-tone XR-7 with the 351 Windsor.', seats=5)

        self.listing(us_org, bronco, '1977 Ford Bronco Ranger', 'Ford', 'Bronco', 1977, 'ID', 'Boise',
                     '38000', vin='U15GLA00001', colour=(40, 90, 60))
        self.listing(ca_org, None, '1978 Pontiac Firebird Esprit', 'Pontiac', 'Firebird', 1978, 'ON',
                     'Toronto', '29500', vin='2S87K8L00002', colour=(200, 170, 40))

        self.stdout.write(self.style.SUCCESS(
            f'Demo data ready (corvette #{corvette.id}). Logins (password {PASSWORD}): '
            'admin@example.com, owner@example.com (US, two 1977 cars), owner.ca@example.com (Canada), '
            'renter@example.com (approved licence).'
        ))

    # ---- builders --------------------------------------------------------------
    def user(self, email, first, last, country, admin=False):
        user, created = User.objects.get_or_create(email=email, defaults={
            'first_name': first, 'last_name': last, 'country': country,
            'role': User.Role.ADMIN if admin else User.Role.MEMBER, 'is_staff': admin,
        })
        if created or not user.has_usable_password():
            user.set_password(PASSWORD)
            user.save(update_fields=['password'])
        if user.email_verified_at is None:  # demo accounts can book, list and message at once
            User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
            user.refresh_from_db()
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
        # Demo only: pretend Stripe Connect onboarding finished. Real payouts need real onboarding.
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

    def car(self, org, reg, *, year, make, model, trim, state, city, rate, weekend, policy, instant, colour,
            description, seats):
        car, _ = Vehicle.objects.get_or_create(registration_number=reg, defaults={
            'organization': org, 'name': '', 'year': year, 'make': make, 'model': model, 'trim': trim,
            'country': org.country, 'state': state, 'city': city, 'daily_rate': Decimal(rate),
            'weekend_rate': Decimal(weekend) if weekend else None, 'cancellation_policy': policy,
            'instant_book': instant, 'description': description, 'drive_mode': Vehicle.DriveMode.SELF_DRIVE,
            'capacity': seats, 'min_days': 1, 'security_deposit': Decimal('500'), 'mileage': 61000,
        })
        from assets.geo_tasks import locate_vehicle

        locate_vehicle(car.pk)  # approximate map position (city centre)
        if not car.images.exists():
            image = VehicleImage(vehicle=car, position=1)
            image.image.save('photo.png', ContentFile(tiny_png(colour)), save=True)
        today = timezone.now().date()
        InsurancePolicy.objects.get_or_create(vehicle=car, defaults={
            'organization': org, 'policy_number': f'DEMO-POL-{reg}', 'provider_name': 'Demo Classic Insurance',
            'coverage_amount': Decimal('250000'), 'active_from': today - timedelta(days=30),
            'active_to': today + timedelta(days=335), 'status': InsurancePolicy.Status.VERIFIED,
        })
        return car

    def listing(self, org, vehicle, title, make, model, year, state, city, price, *, vin, colour):
        listing, _ = SaleListing.objects.get_or_create(organization=org, title=title, defaults={
            'vehicle': vehicle, 'year': year, 'make': make, 'model': model, 'country': org.country,
            'state': state, 'city': city, 'asking_price': Decimal(price), 'negotiable': True, 'vin': vin,
            'title_status': SaleListing.TitleStatus.CLEAN, 'description': f'{title}, documented history.',
            'status': SaleListing.Status.ACTIVE, 'published_at': timezone.now(),
        })
        if not listing.images.exists():
            image = SaleListingImage(listing=listing, position=1)
            image.image.save('photo.png', ContentFile(tiny_png(colour)), save=True)
        return listing
