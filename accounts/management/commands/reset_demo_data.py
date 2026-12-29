"""
Reset a local or test database to the clean demo catalogue, with a few realistic trips, offers,
questions and reviews. Removes everything else: test accounts, test cars, drafts, old trips,
offers and messages.

Runs only with DEBUG on and only when every account is a demo or test account (example.com,
deleted.invalid or vrcrides.test). It needs --yes. Emails and pushes are not sent.

    python manage.py reset_demo_data --yes
"""

import json
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from assets.models import Vehicle, VehicleImage
from bookings.models import BlockedDate, Booking, BookingEvent
from bookings.pricing import compute_quote, local_window, snapshot_fields
from marketplace.models import Favorite, Offer, SaleListing, SaleListingImage, SavedSearch
from messaging.models import Conversation, Message
from payments.models import Payment
from trips.models import Review

from .seed_demo_data import CATALOGUE

TEST_DOMAINS = ('@example.com', '@deleted.invalid', '@vrcrides.test')
S = Booking.Status


def refuse_reason() -> str | None:
    if getattr(settings, 'ENVIRONMENT', 'production') == 'production' or not settings.DEBUG:
        return 'Refusing: reset_demo_data runs only on a local or test site with DEBUG on.'
    others = [e for e in User.objects.values_list('email', flat=True) if not e.lower().endswith(TEST_DOMAINS)]
    if others:
        return f'Refusing: {len(others)} account(s) are not demo or test accounts. Nothing was changed.'
    return None


class Command(BaseCommand):
    help = 'Reset a local or test database to clean demo data (cars, trips, offers, messages).'

    def add_arguments(self, parser):
        parser.add_argument('--yes', action='store_true', help='Confirm: deletes all other data.')

    def handle(self, *args, **options):
        reason = refuse_reason()
        if reason:
            raise CommandError(reason)
        if not options['yes']:
            raise CommandError('This deletes every trip, offer, message and test account. Add --yes.')

        manifest = json.loads((CATALOGUE / 'manifest.json').read_text(encoding='utf-8'))
        keep_emails = {'admin@example.com', 'renter@example.com'} | {e['owner']['email'] for e in manifest}

        with transaction.atomic():
            removed = self.clear(keep_emails)
            call_command('seed_demo_data', stdout=self.stdout)
            self.remove_old_cars(manifest)
            SaleListing.objects.filter(status__in=[SaleListing.Status.UNDER_OFFER, SaleListing.Status.SOLD],
                                       vin__startswith='DEMO').update(status=SaleListing.Status.ACTIVE)
            made = self.stories()

        self.stdout.write(self.style.SUCCESS(f'Removed {removed}. Added {made}.'))

    # ---- clearing ---------------------------------------------------------------
    def clear(self, keep_emails):
        counts = {
            'messages': Message.objects.count(),
            'offers': Offer.objects.count(),
            'trips': Booking.objects.count(),
        }
        Message.objects.all().delete()
        Conversation.objects.all().delete()
        Offer.objects.all().delete()
        Review.objects.all().delete()
        Booking.objects.all().delete()  # payments, events, checks and claims go with them
        BlockedDate.objects.all().delete()
        Favorite.objects.all().delete()
        SavedSearch.objects.all().delete()
        others = User.objects.exclude(email__in=keep_emails)
        counts['test accounts'] = others.count()
        for vehicle in Vehicle.objects.filter(organization__owner__in=others):
            self.delete_car(vehicle)
        for listing in SaleListing.objects.filter(organization__owner__in=others):
            self.delete_listing(listing)
        others.delete()
        return ', '.join(f'{n} {label}' for label, n in counts.items())

    def remove_old_cars(self, manifest):
        """Cars and listings of demo owners that are not in the catalogue (test cars, drafts, old copies)."""
        regs = set(Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True)
                   .values_list('registration_number', flat=True))
        for vehicle in Vehicle.objects.exclude(registration_number__in=regs):
            self.delete_car(vehicle)
        titles = set()
        for e in manifest:
            if e.get('for_sale'):
                trim = f" {e['trim']}" if e.get('trim') else ''
                titles.add(e['for_sale'].get('title') or f"{e['year']} {e['make']} {e['model']}{trim}")
        for listing in SaleListing.objects.exclude(title__in=titles):
            self.delete_listing(listing)

    @staticmethod
    def delete_car(vehicle):
        for image in VehicleImage.objects.filter(vehicle=vehicle):
            image.image.delete(save=False)
        vehicle.delete()

    @staticmethod
    def delete_listing(listing):
        for image in SaleListingImage.objects.filter(listing=listing):
            image.image.delete(save=False)
        listing.delete()

    # ---- stories ----------------------------------------------------------------
    def stories(self):
        renter = User.objects.get(email='renter@example.com')
        sam = User.objects.get(email='owner@example.com')
        corvette = Vehicle.objects.get(registration_number='DEMO-US-1')
        deville = Vehicle.objects.get(registration_number='DEMO-US-2')
        others = list(Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True)
                      .exclude(organization__owner=sam).order_by('id'))
        mustang = next((v for v in others if v.make == 'Ford' and v.model.startswith('Mustang')), others[0])
        beetle = next((v for v in others if v.make == 'Volkswagen'), others[1])
        today = timezone.localdate()

        # Upcoming paid trip, with a short exchange about pickup.
        upcoming = self.trip(renter, corvette, today + timedelta(days=12), 3, S.CONFIRMED,
                             message='Driving it to a wedding in McCall. I will keep it under the speed limit.')
        self.paid(upcoming)
        self.chat(booking=upcoming, lines=[
            (renter, 'Hi Sam, I can pick up around 10. Is there somewhere I can leave my own car?'),
            (sam, 'Morning works. Park in the driveway next to the garage, I will be there.'),
        ])
        # A request Sam has not answered yet.
        self.trip(renter, deville, today + timedelta(days=21), 2, S.REQUESTED,
                  message='Anniversary weekend. We have both driven big American cars before.',
                  expires_at=timezone.now() + timedelta(hours=20))
        # A finished trip with reviews both ways.
        done = self.trip(renter, mustang, today - timedelta(days=40), 2, S.COMPLETED)
        self.paid(done, paid_out=True)
        owner = done.vehicle.organization.owner
        Review.objects.create(booking=done, author=renter, subject=owner, direction='renter_to_owner', rating=5,
                              comment='Clean car, easy handover, and good tips on where to drive.')
        Review.objects.create(booking=done, author=owner, subject=renter, direction='owner_to_renter', rating=5,
                              comment='Returned on time with a full tank. Welcome back any time.')
        # A trip the renter cancelled in time.
        cancelled = self.trip(renter, beetle, today - timedelta(days=18), 2, S.CANCELLED)
        Booking.objects.filter(pk=cancelled.pk).update(
            cancelled_by='renter', cancelled_at=timezone.now() - timedelta(days=30),
            cancellation_reason='Plans changed.', refund_amount=cancelled.total_amount)

        # Cars for sale: an open offer, a counter-offer, and a question.
        listings = list(SaleListing.objects.filter(status=SaleListing.Status.ACTIVE).exclude(organization__owner=renter)
                        .select_related('organization__owner').order_by('id'))
        offers = 0
        if listings:
            first = listings[0]
            Offer.objects.create(listing=first, buyer=renter, amount=(first.asking_price * Decimal('0.92')).quantize(Decimal('100')),
                                 currency=first.currency, message='Cash buyer, can pick up within two weeks.',
                                 expires_at=timezone.now() + timedelta(days=5))
            offers += 1
        if len(listings) > 1:
            second = listings[1]
            mine = Offer.objects.create(listing=second, buyer=renter, amount=(second.asking_price * Decimal('0.85')).quantize(Decimal('100')),
                                        currency=second.currency, message='Would you take this?',
                                        status=Offer.Status.COUNTERED, responded_at=timezone.now() - timedelta(hours=3),
                                        expires_at=timezone.now() + timedelta(days=5))
            Offer.objects.create(listing=second, buyer=renter, made_by=Offer.Party.SELLER, parent=mine,
                                 amount=(second.asking_price * Decimal('0.95')).quantize(Decimal('100')),
                                 currency=second.currency, message='I can meet you here. It has new brakes.',
                                 expires_at=timezone.now() + timedelta(days=5))
            offers += 1
        if len(listings) > 2:
            third = listings[2]
            self.chat(listing=third, buyer=renter, lines=[
                (renter, 'Is there any rust under the carpets or in the trunk?'),
                (third.organization.owner, 'Small surface rust in the trunk well, treated last year. Floors are solid.'),
            ])
        # A saved search with alerts on, so the saved-search email has a real search to show.
        SavedSearch.objects.create(user=renter, kind=SavedSearch.Kind.RENT, name='Classics in California',
                                   params={'country': 'US', 'state': 'CA'})
        return f'4 trips, {offers} offers, 2 conversations, 2 reviews, 1 saved search'

    def trip(self, renter, vehicle, start, days, status, message='', expires_at=None):
        start_at, end_at = local_window(vehicle, start, start + timedelta(days=days))
        quote = compute_quote(vehicle=vehicle, start_at=start_at, end_at=end_at)
        now = timezone.now()
        stamps = {}
        if status in (S.CONFIRMED, S.COMPLETED):
            stamps = {'accepted_at': now - timedelta(days=2), 'confirmed_at': now - timedelta(days=2)}
        if status == S.COMPLETED:
            stamps.update(started_at=start_at, completed_at=end_at)
        booking = Booking.objects.create(user=renter, vehicle=vehicle, start_at=start_at, end_at=end_at,
                                         status=status, renter_message=message, expires_at=expires_at,
                                         **snapshot_fields(quote), **stamps)
        BookingEvent.objects.create(booking=booking, from_status='', to_status=status, actor=renter,
                                    actor_role='renter', reason='demo data')
        return booking

    @staticmethod
    def paid(booking, paid_out=False):
        Payment.objects.create(
            customer=booking.user, organization=booking.vehicle.organization, booking=booking,
            amount=booking.total_amount, currency=booking.currency, status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id=f'pi_demo_{booking.pk}',
            commission_amount=booking.commission_amount, host_payout_amount=booking.owner_payout_amount,
            payout_status=Payment.PayoutStatus.PAID if paid_out else Payment.PayoutStatus.PENDING,
            payout_due_at=booking.end_at + timedelta(days=1),
        )

    @staticmethod
    def chat(lines, booking=None, listing=None, buyer=None):
        conv = Conversation.objects.create(booking=booking, sale_listing=listing, buyer=buyer)
        people = {who for who, _ in lines}
        conv.participants.set(people)
        when = timezone.now() - timedelta(hours=len(lines) * 2)
        for i, (who, body) in enumerate(lines):
            msg = Message.objects.create(conversation=conv, sender=who, body=body)
            sent = when + timedelta(hours=i * 2)
            Message.objects.filter(pk=msg.pk).update(created_at=sent, read_at=sent + timedelta(minutes=30) if i < len(lines) - 1 else None)
        Conversation.objects.filter(pk=conv.pk).update(last_message_at=when + timedelta(hours=(len(lines) - 1) * 2))
        return conv

