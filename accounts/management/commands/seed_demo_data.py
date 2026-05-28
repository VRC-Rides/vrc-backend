import os
from datetime import timedelta
from decimal import Decimal
import random

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from accounts.models import User
from assets.models import Package, Vehicle
from bookings.models import Booking
from organizations.models import Organization, OrganizationMember


class Command(BaseCommand):
    help = "Seed idempotent demo data for local and QA environments."

    def handle(self, *args, **options):
        # Production safety: this command creates known accounts with public
        # default passwords (Admin@123 etc.). Running it against a production
        # DB would create an open superuser. Block unless DEBUG=True or the
        # operator explicitly sets ALLOW_DEMO_SEED=yes.
        if not settings.DEBUG and os.getenv("ALLOW_DEMO_SEED", "").lower() != "yes":
            raise CommandError(
                "Refusing to seed demo data: DEBUG=False and ALLOW_DEMO_SEED "
                "is not 'yes'. This command would create accounts with public "
                "default passwords. Set ALLOW_DEMO_SEED=yes only on isolated "
                "QA/staging environments, never on production."
            )

        random.seed(42)
        self.stdout.write(self.style.WARNING("Seeding demo data..."))

        admin_user, _ = User.objects.get_or_create(
            email="admin@vrcrides.com",
            defaults={
                "role": User.Role.ADMIN,
                "country": User.Country.US,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        if not admin_user.has_usable_password():
            admin_user.set_password("Admin@123")
            admin_user.save(update_fields=["password"])

        host_user, _ = User.objects.get_or_create(
            email="host@vrcrides.com",
            defaults={
                "role": User.Role.HOST_STAFF,
                "country": User.Country.IN,
                "is_staff": False,
            },
        )
        if not host_user.has_usable_password():
            host_user.set_password("Host@123")
            host_user.save(update_fields=["password"])

        customer_user, _ = User.objects.get_or_create(
            email="customer@vrcrides.com",
            defaults={
                "role": User.Role.CUSTOMER,
                "country": User.Country.US,
                "is_staff": False,
            },
        )
        if not customer_user.has_usable_password():
            customer_user.set_password("Customer@123")
            customer_user.save(update_fields=["password"])

        org_us, _ = Organization.objects.get_or_create(
            name="Classic Wheels US",
            defaults={"owner": host_user, "is_verified": True},
        )
        org_in, _ = Organization.objects.get_or_create(
            name="Retro Rides India",
            defaults={"owner": host_user, "is_verified": True},
        )

        OrganizationMember.objects.get_or_create(
            user=host_user,
            organization=org_us,
            defaults={"role": OrganizationMember.Role.OWNER},
        )
        OrganizationMember.objects.get_or_create(
            user=host_user,
            organization=org_in,
            defaults={"role": OrganizationMember.Role.OWNER},
        )

        packages = [
            ("City Classic - 2 Hours", "Ideal for city tours and photoshoots.", 120, Decimal("149.00")),
            ("Wedding Premium - 4 Hours", "Decor-ready premium package.", 240, Decimal("299.00")),
            ("Weekend Heritage - 8 Hours", "Full-day heritage driving experience.", 480, Decimal("499.00")),
        ]
        package_objs = []
        for name, description, duration, price in packages:
            pkg, _ = Package.objects.get_or_create(
                name=name,
                defaults={
                    "description": description,
                    "duration_minutes": duration,
                    "base_price": price,
                    "is_active": True,
                },
            )
            package_objs.append(pkg)

        vehicle_rows = [
            ("1967 Mustang Fastback", "classic", "Austin", "Texas", "US-MUS-001", 4, org_us),
            ("1972 VW Beetle", "vintage", "Boise", "Idaho", "US-BET-002", 4, org_us),
            ("1965 Impala", "retro", "Dallas", "Texas", "US-IMP-003", 5, org_us),
            ("1959 Cadillac", "classic", "Houston", "Texas", "US-CAD-004", 5, org_us),
            ("1971 Ambassador", "classic", "Hyderabad", "Telangana", "IN-AMB-101", 5, org_in),
            ("1960 Fiat 1100", "vintage", "Vijayawada", "Andhra Pradesh", "IN-FIA-102", 4, org_in),
            ("1968 Standard Herald", "retro", "Visakhapatnam", "Andhra Pradesh", "IN-HER-103", 4, org_in),
            ("1970 Contessa Classic", "classic", "Tirupati", "Andhra Pradesh", "IN-CON-104", 5, org_in),
        ]

        vehicles = []
        for name, category, city, state, reg_number, capacity, organization in vehicle_rows:
            vehicle, _ = Vehicle.objects.get_or_create(
                registration_number=reg_number,
                defaults={
                    "name": name,
                    "category": category,
                    "city": city,
                    "state": state,
                    "capacity": capacity,
                    "organization": organization,
                    "is_active": True,
                },
            )
            vehicles.append(vehicle)

        for index, vehicle in enumerate(vehicles[:4], start=1):
            start_at = timezone.now() + timedelta(days=index + 1)
            end_at = start_at + timedelta(hours=4)
            package = random.choice(package_objs)
            Booking.objects.get_or_create(
                user=customer_user,
                vehicle=vehicle,
                package=package,
                start_at=start_at,
                end_at=end_at,
                defaults={
                    "status": Booking.Status.CREATED,
                    "total_amount": package.base_price,
                },
            )

        self.stdout.write(self.style.SUCCESS("Demo data seeded successfully."))
        self.stdout.write("Credentials:")
        self.stdout.write("  admin@vrcrides.com / Admin@123")
        self.stdout.write("  host@vrcrides.com / Host@123")
        self.stdout.write("  customer@vrcrides.com / Customer@123")
