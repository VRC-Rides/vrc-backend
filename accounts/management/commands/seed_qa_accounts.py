"""QA site only: three named test accounts with things to do (python manage.py seed_qa_accounts).

    admin  - super admin with full access
    owner  - approved owner with a few cars to rent and for sale, a booking request waiting for an answer,
             an offer and a message to answer
    renter - approved renter (license approved) with one upcoming and one past trip

Emails and passwords come from the environment (QA_ADMIN_EMAIL, QA_OWNER_EMAIL, QA_RENTER_EMAIL and the matching
*_PASSWORD), which the QA server reads from SSM; nothing is printed. Accounts are marked is_qa_account, so the live
site refuses them at login (accounts/backends.py). Needs the demo data (seed_demo_data) first. Safe to run again:
passwords are reset, the cars and activity are made once. No emails are sent while seeding.
"""

import os
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.backends import qa_accounts_allowed
from accounts.models import User

ROLES = ('admin', 'owner', 'renter')
QA_REG_PREFIX = 'QA-OWNER-'


def retire_copied_demo_cars() -> int:
    """The QA owner's garage holds copies of three demo cars; the demo originals come off the site so no car is
    listed twice. They are only hidden (is_active False): their bookings, payments and messages stay as they are.
    Returns how many were hidden."""
    from assets.models import Vehicle

    hidden = 0
    for copy in Vehicle.objects.filter(registration_number__startswith=QA_REG_PREFIX):
        hidden += Vehicle.objects.filter(
            registration_number__startswith='DEMO-', is_active=True, year=copy.year, make=copy.make,
            model=copy.model, city=copy.city, country=copy.country).update(is_active=False)
    return hidden


def refuse_reason() -> str | None:
    if not qa_accounts_allowed():
        return f'Refusing to make QA accounts on {settings.ENVIRONMENT!r}: QA site and development only.'
    return None


class Command(BaseCommand):
    help = 'QA site only: the admin, owner and renter test accounts, with activity.'

    def handle(self, *args, **options):
        reason = refuse_reason()
        if reason:
            raise CommandError(reason)
        creds = {}
        for role in ROLES:
            email = os.getenv(f'QA_{role.upper()}_EMAIL', '').strip().lower()
            password = os.getenv(f'QA_{role.upper()}_PASSWORD', '')
            if not email or len(password) < 16:
                raise CommandError(f'Set QA_{role.upper()}_EMAIL and QA_{role.upper()}_PASSWORD (16+ characters).')
            creds[role] = (email, password)
        if len({c[0] for c in creds.values()}) != 3 or len({c[1] for c in creds.values()}) != 3:
            raise CommandError('The three QA accounts need different emails and different passwords.')

        from accounts.management.commands.seed_demo_data import Command as Demo
        from notifications.services import muted

        demo = Demo()
        demo.password = 'unused'
        with muted(), transaction.atomic():
            admin = self.account(*creds['admin'], 'Srini', 'Admin', admin=True)
            owner = self.account(*creds['owner'], 'VRC', 'Owner')
            renter = self.account(*creds['renter'], 'Deep', 'Renter')
            org = demo.verified_org(owner, 'VRC Rides QA garage', 'US', admin)
            demo.licence(renter, admin)
            cars = self.owner_cars(org)
            retire_copied_demo_cars()
            self.owner_listings(org, cars)
        # Activity runs through the real booking and payment code, outside the seeding transaction.
        with muted():
            self.activity(owner, renter, org, cars)
        self.stdout.write(self.style.SUCCESS('QA accounts ready: admin, owner, renter (passwords not shown).'))

    # ---- accounts ---------------------------------------------------------------
    def account(self, email, password, first, last, admin=False):
        user = User.objects.filter(email__iexact=email).first()
        if user is None:
            user = User(email=email, first_name=first, last_name=last, country='US')
        user.is_qa_account = True
        user.is_active = True
        user.deleted_at = None
        if admin:
            user.is_staff = user.is_superuser = True
            user.role = User.Role.ADMIN
        user.set_password(password)
        user.save()
        if user.email_verified_at is None:
            User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
        return user

    # ---- owner's cars -----------------------------------------------------------
    def owner_cars(self, org):
        """Three demo cars copied into the owner's garage (two book instantly, one by request)."""
        from assets.models import Vehicle, VehicleImage
        from insurance.models import InsurancePolicy

        existing = list(Vehicle.objects.filter(organization=org, registration_number__startswith=QA_REG_PREFIX)
                        .order_by('registration_number'))
        if len(existing) >= 3:
            # Keep their area in step with the demo cars of the same city (ZIP and neighborhood).
            for car in existing:
                src = (Vehicle.objects.filter(registration_number__startswith='DEMO-', country=car.country,
                                              city=car.city).exclude(neighborhood='').order_by('id').first())
                if src and (car.postal_code, car.neighborhood) != (src.postal_code, src.neighborhood):
                    car.postal_code, car.neighborhood = src.postal_code, src.neighborhood
                    car.save(update_fields=['postal_code', 'neighborhood'])
            return existing
        sources = list(Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True,
                                              country='US', daily_rate__isnull=False).order_by('id')[:3])
        if len(sources) < 3:
            raise CommandError('Run seed_demo_data first (needs three US demo cars).')
        today = timezone.now().date()
        cars = []
        for n, src in enumerate(sources, start=1):
            images = list(src.images.all())
            policy = InsurancePolicy.objects.filter(vehicle=src).first()
            src.pk = src.id = None
            src._state.adding = True
            src.organization = org
            src.registration_number = f'{QA_REG_PREFIX}{n}'
            src.instant_book = n != 3
            src.save()
            for img in images:
                img.pk = img.id = None
                img._state.adding = True
                img.vehicle = src
                img.save()
            if policy is not None:
                InsurancePolicy.objects.create(
                    vehicle=src, organization=org, policy_number=f'QA-POL-{n}', provider_name=policy.provider_name,
                    coverage_amount=policy.coverage_amount, active_from=today - timedelta(days=30),
                    active_to=today + timedelta(days=335), status=InsurancePolicy.Status.VERIFIED)
            cars.append(src)
        return cars

    def owner_listings(self, org, cars):
        """Two cars for sale: one of the rental cars and one more."""
        from marketplace.models import SaleListing

        if SaleListing.objects.filter(organization=org).count() >= 2:
            return
        src = (SaleListing.objects.filter(status=SaleListing.Status.ACTIVE, country='US')
               .exclude(organization=org).order_by('id').first())
        now = timezone.now()
        base = dict(country='US', title_status=SaleListing.TitleStatus.CLEAN, negotiable=True,
                    status=SaleListing.Status.ACTIVE, published_at=now)
        car = cars[0]
        SaleListing.objects.create(
            organization=org, vehicle=car, title=f'{car.year} {car.make} {car.model}', year=car.year, make=car.make,
            model=car.model, state=car.state, city=car.city, asking_price=Decimal('38500'),
            vin=f'QA{car.year}0001', description=car.description, mileage=car.mileage, **base)
        if src is not None:
            images = list(src.images.all())
            src.pk = src.id = None
            src._state.adding = True
            src.organization = org
            src.vehicle = None
            src.vin = f'QA{src.year}0002'
            src.published_at = now
            src.status = SaleListing.Status.ACTIVE
            src.save()
            for img in images:
                img.pk = img.id = None
                img._state.adding = True
                img.listing = src
                img.save()

    # ---- activity ---------------------------------------------------------------
    def activity(self, owner, renter, org, cars):
        from bookings.models import Booking
        from marketplace.models import Offer, SaleListing
        from marketplace.services import make_offer
        from messaging.models import Conversation, Message

        demo_renter = User.objects.filter(email='renter@example.com').first()
        if demo_renter is None:
            raise CommandError('Run seed_demo_data first (needs renter@example.com).')

        # A request waiting for the owner's answer (renter's card held).
        if not Booking.objects.filter(vehicle=cars[2], user=demo_renter, status=Booking.Status.HELD).exists():
            self.book_and_pay(demo_renter, cars[2], days_ahead=21)

        # An offer to answer.
        listing = SaleListing.objects.filter(organization=org, status=SaleListing.Status.ACTIVE).first()
        if listing and not Offer.objects.filter(listing=listing, buyer=demo_renter).exists():
            make_offer(listing, demo_renter, listing.asking_price * Decimal('0.9'),
                       'Would you take a little less? I can pick it up this month.')

        # A message to answer, about the waiting request.
        held = Booking.objects.filter(vehicle=cars[2], user=demo_renter).order_by('-id').first()
        if held and not Conversation.objects.filter(booking=held).exists():
            conv = Conversation.objects.create(booking=held, last_message_at=timezone.now())
            conv.participants.add(owner, demo_renter)
            Message.objects.create(conversation=conv, sender=demo_renter,
                                   body='Hi, is it fine if I pick the car up around 11 instead of 10?')

        # The renter: one upcoming trip with someone else's car, one past trip.
        others = [c for c in self.other_instant_cars(org)]
        if others and not Booking.objects.filter(user=renter, status=Booking.Status.CONFIRMED).exists():
            self.book_and_pay(renter, others[0], days_ahead=14)
        if len(others) > 1 and not Booking.objects.filter(user=renter, status=Booking.Status.COMPLETED).exists():
            self.past_trip(renter, others[1])

    @staticmethod
    def other_instant_cars(org):
        from assets.models import Vehicle

        return list(Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True, instant_book=True,
                                           country='US').exclude(organization=org).order_by('id')[:2])

    @staticmethod
    def book_and_pay(user, vehicle, *, days_ahead):
        """A booking through the real code, paid with the QA test payment (no real money)."""
        from bookings.pricing import local_window
        from bookings.services import create_booking
        from payments.models import TestPaymentIntent
        from payments.services import create_booking_payment, mark_payment_authorized, test_payments_active

        if not test_payments_active():
            raise CommandError('Test payments are off (QA_TOOLS with no Stripe key is needed to seed trips).')
        start = timezone.now().date() + timedelta(days=days_ahead)
        for shift in range(0, 60, 3):
            s, e = local_window(vehicle, start + timedelta(days=shift), start + timedelta(days=shift + 2))
            try:
                booking = create_booking(user=user, vehicle=vehicle, start_at=s, end_at=e,
                                         message='QA test booking.')
                break
            except Exception:  # noqa: BLE001 - dates taken: try later ones
                continue
        else:
            return None
        payment = create_booking_payment(booking=booking, customer=user)
        TestPaymentIntent.objects.filter(pk=payment.transaction_id).update(status='requires_capture')
        mark_payment_authorized(payment=payment)
        return booking

    @staticmethod
    def past_trip(user, vehicle):
        """A finished trip last month (written directly: the booking code only books future dates)."""
        from bookings.models import Booking
        from bookings.pricing import compute_quote, local_window, snapshot_fields

        today = date.today()
        s, e = local_window(vehicle, today - timedelta(days=40), today - timedelta(days=38))
        quote = compute_quote(vehicle=vehicle, start_at=s, end_at=e)
        Booking.objects.create(user=user, vehicle=vehicle, start_at=s, end_at=e, status=Booking.Status.COMPLETED,
                               owner_approved_at=s - timedelta(days=5), **snapshot_fields(quote))
