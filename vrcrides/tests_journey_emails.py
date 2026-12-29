"""
Every email a journey sends: the right person, plain words, the right link, money with its
currency, dates in the car's time zone. Payment is the in-memory FakeStripe (simulated).
Also: two people booking the same days, last-minute pickups and the US clock change.
"""

import threading
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core import mail
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking
from bookings.services import BookingError, cancel_booking, create_booking
from bookings.tasks import send_trip_reminders
from marketplace.models import Offer, SaleListing
from marketplace.services import accept_offer, counter_offer, decline_offer, make_offer
from marketplace.tests import MarketBase
from messaging.services import conversation_for_booking, send_message
from trips.models import DamageClaim
from trips.services import submit_review
from trips.tests import TrustBase
from vrcrides.testing import days_from_now, make_car, make_org, make_user, owner_with_car

D = Decimal
SITE = 'https://vrcrides.example'


def usd(amount, currency='USD'):
    """Amounts as the emails and the website show them: whole amounts without cents."""
    from notifications.emails import money_text

    return money_text(currency, amount)


def sent_to(user):
    return [m for m in mail.outbox if m.to == [user.email]]


def one(testcase, user, subject_part):
    found = [m for m in sent_to(user) if subject_part.lower() in m.subject.lower()]
    testcase.assertEqual(len(found), 1, f'{user.email}: {[m.subject for m in mail.outbox]}')
    return found[0]


@override_settings(FRONTEND_BASE_URL=SITE)
class BookingEmailTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.request_car = make_car(self.org, daily_rate='200.00', instant=False, policy='flexible')
        mail.outbox.clear()

    def run_commit(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_request_hold_accept_each_email_goes_to_the_right_person(self):
        # Card hold (2026-12-28): card step, card held, owner asked, owner accepts, card charged.
        start = days_from_now(20)
        with self.run_commit():
            booking = create_booking(user=self.renter, vehicle=self.request_car, start_at=start,
                                     end_at=start + timedelta(days=2))
        step = one(self, self.renter, 'add your card')
        self.assertIn('You are charged only when the owner approves', step.body)
        self.assertEqual(sent_to(self.owner), [])  # the owner is not bothered before the card is held

        mail.outbox.clear()
        with self.run_commit():
            self.hold(booking)
        held = one(self, self.renter, 'Card held')
        self.assertIn("You are charged only after the owner's approval", held.body)
        self.assertIn("the owner's approval", held.body)
        asked = one(self, self.owner, 'Request to accept')
        self.assertIn("card is held", asked.body)
        self.assertIn(f'{SITE}/dashboard/bookings/{booking.id}', asked.body)
        self.assertEqual(len(mail.outbox), 2)  # nobody else, and no admin

        mail.outbox.clear()
        from bookings.services import accept_request

        booking.refresh_from_db()
        with self.run_commit():
            accept_request(booking, actor=self.owner)
        paid = one(self, self.renter, 'Confirmed:')
        self.assertIn(usd(booking.total_amount), paid.body)
        self.assertNotIn('USD', paid.body)
        self.assertIn(f'{SITE}/dashboard/bookings/{booking.id}', paid.body)
        confirmed = one(self, self.owner, 'confirmed')
        self.assertIn(self.request_car.name, confirmed.subject)
        self.assertRegex(confirmed.body, r'payout of \$\d')

    def test_dates_are_words_in_the_cars_time_zone_not_utc(self):
        # Pickup 8 pm in Toronto is 01:00 UTC the next day: the email must say the Toronto day.
        owner, org, car = owner_with_car(country='CA', instant=False)
        self.assertEqual(car.timezone, 'America/Toronto')
        pickup = datetime.combine(date.today() + timedelta(days=15), datetime.min.time().replace(hour=20),
                                  tzinfo=ZoneInfo('America/Toronto'))
        with self.run_commit():
            create_booking(user=self.renter, vehicle=car, start_at=pickup, end_at=pickup + timedelta(days=2))
        body = one(self, self.renter, 'add your card').body
        # Pickup in the details box, on the Toronto day.
        self.assertIn(f'Pickup: {pickup.strftime("%b")} {pickup.day}, {pickup.year}, 8:00 PM', body)
        self.assertNotRegex(body, r'\d{4}-\d{2}-\d{2}')

    def test_decline_tells_the_renter_the_reason_and_nobody_else(self):
        start = days_from_now(20)
        booking = create_booking(user=self.renter, vehicle=self.request_car, start_at=start,
                                 end_at=start + timedelta(days=2))
        self.hold(booking)
        booking.refresh_from_db()
        mail.outbox.clear()
        from bookings.services import decline_request

        with self.run_commit():
            decline_request(booking, actor=self.owner, reason='Car is in the shop')
        declined = one(self, self.renter, 'not approved')
        self.assertIn('hold on your card is released', declined.body)
        self.assertIn('You were not charged', declined.body)
        self.assertIn('Reason: car is in the shop.', declined.body)
        self.assertEqual(sent_to(self.owner), [])

    def test_cancel_by_renter_and_by_owner_say_who_and_the_refund(self):
        for actor_is_owner in (False, True):
            mail.outbox.clear()
            booking = self.book(car=self.car, start_days=30)
            self.pay(booking)
            self.move_pickup(booking, 48)
            actor = self.owner if actor_is_owner else self.renter
            with self.run_commit():
                booking = cancel_booking(booking, user=actor, reason='Plans changed')
            refund = usd(booking.refund_amount)
            self.assertEqual(booking.refund_amount, booking.total_amount)  # 100% more than 24 h out
            renter_mail = one(self, self.renter, 'canceled')
            owner_mail = one(self, self.owner, 'canceled')
            if actor_is_owner:
                self.assertIn('The owner canceled', renter_mail.body)
                self.assertIn('You canceled', owner_mail.body)
            else:
                self.assertIn('You canceled', renter_mail.body)
                self.assertIn('The renter canceled', owner_mail.body)
            self.assertIn(f'Refund: {refund}', renter_mail.body)
            self.assertNotIn('Refund', owner_mail.body)
            self.assertIn('Reason: plans changed.', owner_mail.body if not actor_is_owner else renter_mail.body)

    def test_half_refund_email_matches_the_policy(self):
        booking = self.book(car=self.car, start_days=30)
        self.pay(booking)
        self.move_pickup(booking, 10)  # flexible, inside 24 h: half back
        mail.outbox.clear()
        with self.run_commit():
            booking = cancel_booking(booking, user=self.renter)
        half = (booking.total_amount / 2).quantize(D('0.01'))
        self.assertEqual(booking.refund_amount, half)
        self.assertIn(f'Refund: {usd(half)}', one(self, self.renter, 'canceled').body)

    def test_cancel_with_no_refund_says_so_instead_of_staying_silent(self):
        strict = make_car(self.org, daily_rate='100.00', policy='strict')
        booking = self.book(car=strict, start_days=30)
        self.pay(booking)
        self.move_pickup(booking, 20)
        mail.outbox.clear()
        with self.run_commit():
            cancel_booking(booking, user=self.renter)
        body = one(self, self.renter, 'canceled').body
        self.assertIn('No refund applies', body)

    def test_unpaid_request_cancel_does_not_mention_a_refund(self):
        start = days_from_now(20)
        booking = create_booking(user=self.renter, vehicle=self.request_car, start_at=start,
                                 end_at=start + timedelta(days=2))
        mail.outbox.clear()
        with self.run_commit():
            cancel_booking(booking, user=self.renter)
        self.assertNotIn('efund', one(self, self.renter, 'canceled').body)

    def move_pickup(self, booking, hours):
        start = timezone.now() + timedelta(hours=hours)
        Booking.objects.filter(pk=booking.pk).update(start_at=start, end_at=start + timedelta(days=2))
        booking.refresh_from_db()

    def test_trip_reminder_uses_the_cars_clock(self):
        booking = self.book(car=self.car, start_days=1)
        self.pay(booking)
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=5))
        mail.outbox.clear()
        with self.run_commit():
            self.assertEqual(send_trip_reminders(), 1)
        renter_mail = one(self, self.renter, 'starts soon')
        self.assertRegex(renter_mail.body, r'Pickup: [A-Z][a-z]{2} \d{1,2}, \d{4}, \d{1,2}:\d{2} (AM|PM)\n')
        self.assertIn('Time zone: Mountain time', renter_mail.body)
        self.assertIn(self.car.name, renter_mail.body)
        owner_mail = one(self, self.owner, 'starts soon')
        self.assertIn(f'{SITE}/dashboard/bookings/{booking.id}', owner_mail.body)

    def test_canadian_car_shows_ca_dollars_everywhere(self):
        owner, org, car = owner_with_car(country='CA', instant=True)
        booking = self.book(car=car, start_days=20)
        mail.outbox.clear()
        with self.run_commit():
            self.pay(booking)
        paid = one(self, self.renter, 'Confirmed:')
        self.assertIn(usd(booking.total_amount, 'CAD'), paid.body)
        self.assertNotIn('CAD', paid.body)
        self.assertIn('CA$', one(self, owner, 'confirmed').body)
        mail.outbox.clear()
        self.move_pickup(booking, 100)
        with self.run_commit():
            cancel_booking(booking, user=owner)
        self.assertIn(f'Refund: {usd(booking.total_amount, "CAD")}', one(self, self.renter, 'canceled').body)

    def test_message_email_goes_to_the_other_side_with_the_thread_link(self):
        booking = self.book(car=self.car, start_days=20)
        conversation = conversation_for_booking(booking, self.renter)
        mail.outbox.clear()
        with self.run_commit():
            send_message(conversation, self.renter, 'Can I pick up at noon?')
        mine = sent_to(self.renter)
        self.assertEqual(mine, [])
        got = one(self, self.owner, 'New message')
        self.assertIn('Can I pick up at noon?', got.body)
        self.assertIn(f'{SITE}/dashboard/messages/{conversation.id}', got.body)


@override_settings(FRONTEND_BASE_URL=SITE)
class DamageClaimEmailTests(TrustBase):
    def completed_with_deposit(self, deposit='300'):
        from trips.tests import DamageClaimTests

        return DamageClaimTests.completed_with_deposit(self, deposit)

    def test_owner_opens_admin_decides_each_side_hears_it(self):
        from trips.tests import png

        booking, _payment = self.completed_with_deposit()
        mail.outbox.clear()
        self.client.force_authenticate(self.owner)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(reverse('booking-damage-claim', args=[booking.id]), {
                'description': 'Scratched door', 'amount_requested': '150.00', 'photos': [png()]}, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        opened = one(self, self.renter, 'Damage claim:')
        self.assertIn('$150', opened.body)
        self.assertIn('scratched door', opened.body)
        self.assertIn(f'{SITE}/dashboard/bookings/{booking.id}', opened.body)
        self.assertEqual(sent_to(self.owner), [])
        self.assertEqual(len(sent_to(self.admin)), 1)  # the admin queue is told
        self.assertIn('$150', sent_to(self.admin)[0].body)

        self.assertIn('Only up to $150 can be taken through VRC Rides', opened.body)
        self.assertIn('Answer it on the booking page by ', opened.body)

        claim = DamageClaim.objects.get(booking=booking)
        mail.outbox.clear()
        self.client.force_authenticate(self.renter)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(reverse('damage-claim-answer', args=[claim.id]), {'text': 'It was already there.'},
                                   format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        one(self, self.owner, 'The renter answered your damage claim')
        mail.outbox.clear()
        self.client.force_authenticate(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(reverse('damage-claim-decide', args=[claim.id]),
                                   {'outcome': 'part', 'amount': '120.00', 'reason': 'Agreed'})
        self.assertEqual(res.status_code, 200, res.data)
        to_owner = one(self, self.owner, 'Damage claim decided')
        to_renter = one(self, self.renter, 'Damage claim decided')
        for msg in (to_owner, to_renter):
            self.assertIn('approved in part', msg.body)
            self.assertIn('Agreed', msg.body)
        # The renter reads what was taken; the owner reads that it is sent to them (automatically, once).
        self.assertIn('$120 is taken from your deposit and the rest is released', to_renter.body)
        self.assertIn("$120 is taken from the renter's deposit and sent to your Stripe account", to_owner.body)
        one(self, self.owner, 'Damage claim money sent: $120')
        self.assertEqual(sent_to(self.admin), [])  # the admin who decided is not emailed


@override_settings(FRONTEND_BASE_URL=SITE)
class ReviewEmailTests(TrustBase):
    def test_each_side_is_told_of_the_others_review(self):
        booking = self.book(start_days=2)
        self.pay(booking)
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.COMPLETED, completed_at=timezone.now())
        booking.refresh_from_db()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            submit_review(booking=booking, user=self.renter, rating=5, comment='Lovely car')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.owner.email])
        self.assertIn('5-star review', mail.outbox[0].body)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            submit_review(booking=booking, user=self.owner, rating=4, comment='Careful renter')
        self.assertEqual([m.to for m in mail.outbox], [[self.renter.email]])


@override_settings(FRONTEND_BASE_URL=SITE)
class OfferEmailTests(MarketBase):
    def test_offer_counter_accept_decline_each_link_is_for_the_reader(self):
        listing = self.listing(price='38000')
        with self.captureOnCommitCallbacks(execute=True):
            offer = make_offer(listing, self.buyer, '33000', 'Cash')
        got = one(self, self.seller, 'New offer')
        self.assertIn('$33,000', got.body)
        self.assertIn('Cash', got.body)
        self.assertIn(f'{SITE}/dashboard/selling/{listing.id}', got.body)
        self.assertEqual(sent_to(self.buyer), [])

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            counter = counter_offer(offer, self.seller, '36000')
        buyer_mail = one(self, self.buyer, 'Counter-offer')
        self.assertIn('$36,000', buyer_mail.body)
        self.assertIn(f'{SITE}/dashboard/buying', buyer_mail.body)
        self.assertEqual(sent_to(self.seller), [])

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            counter2 = counter_offer(counter, self.buyer, '34500')
        seller_mail = one(self, self.seller, 'Counter-offer')
        self.assertIn('$34,500', seller_mail.body)
        self.assertIn(f'{SITE}/dashboard/selling/{listing.id}', seller_mail.body)  # not the buyer's page
        self.assertNotIn('/dashboard/buying', seller_mail.body)

        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            decline_offer(counter2, self.seller)
        declined = one(self, self.buyer, 'Offer declined')
        self.assertIn('The seller declined your offer', declined.body)

        # A buyer declining the seller's counter tells the seller, in the seller's words and link.
        offer2 = make_offer(listing, self.buyer, '30000')
        counter3 = counter_offer(offer2, self.seller, '35000')
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            decline_offer(counter3, self.buyer)
        told = one(self, self.seller, 'Counter-offer declined')
        self.assertIn('declined your counter-offer', told.body)
        self.assertNotIn('Your offer was declined', told.body)
        self.assertIn(f'{SITE}/dashboard/selling/{listing.id}', told.body)

    def test_accept_tells_both_and_marks_listing_under_offer(self):
        listing = self.listing(price='38000')
        offer = make_offer(listing, self.buyer, '37000')
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            accept_offer(offer, self.seller)
        buyer_mail = one(self, self.buyer, 'Offer accepted')
        seller_mail = one(self, self.seller, 'You accepted an offer')
        self.assertIn('$37,000', buyer_mail.body)
        self.assertIn('$37,000', seller_mail.body)
        for msg in (buyer_mail, seller_mail):
            self.assertIn('does not handle payment', msg.body)
        self.assertEqual(SaleListing.objects.get(pk=listing.pk).status, SaleListing.Status.UNDER_OFFER)

    def test_canadian_listing_offer_is_in_ca_dollars(self):
        listing = self.listing(price='45000', country='CA')
        with self.captureOnCommitCallbacks(execute=True):
            make_offer(listing, self.buyer, '41000')
        self.assertIn('CA$41,000', one(self, self.seller, 'New offer').body)

    def test_expired_offer_tells_only_the_waiting_side(self):
        from marketplace.services import expire_offers

        listing = self.listing(price='38000')
        offer = make_offer(listing, self.buyer, '30000')
        Offer.objects.filter(pk=offer.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(expire_offers(), 1)
        self.assertEqual([m.to for m in mail.outbox], [[self.buyer.email]])
        # The offer is over, so the buyer is pointed at similar cars.
        self.assertIn(f'{SITE}/buy', mail.outbox[0].body)
        self.assertIn('expired', mail.outbox[0].subject.lower())


@override_settings(FRONTEND_BASE_URL=SITE)
class SavedSearchEmailTests(MarketBase):
    def test_alert_goes_to_the_searcher_only_and_stops_when_alerts_are_off(self):
        from marketplace.models import SavedSearch
        from marketplace.tasks import send_saved_search_alerts

        saved = SavedSearch.objects.create(user=self.buyer, kind='buy', name='Pontiacs', params={'make': 'Pontiac'})
        SavedSearch.objects.filter(pk=saved.pk).update(created_at=timezone.now() - timedelta(hours=1))
        self.listing()
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(send_saved_search_alerts(), 1)
        self.assertEqual([m.to for m in mail.outbox], [[self.buyer.email]])
        body = mail.outbox[0].body
        self.assertIn('"Pontiacs"', body)
        self.assertIn(f'{SITE}/buy', body)

        SavedSearch.objects.filter(pk=saved.pk).update(alerts_enabled=False, last_alerted_at=timezone.now() - timedelta(hours=2))
        self.listing(model='Trans Am')
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(send_saved_search_alerts(), 0)
        self.assertEqual(mail.outbox, [])


class ClockAndDaysTests(TrustBase):
    """Last-minute pickups and the US clock change."""

    def test_clock_change_weekend_is_priced_by_nights_not_hours(self):
        # US clocks go forward on the second Sunday of March: that night is 23 hours long.
        year = date.today().year if date.today() < date(date.today().year, 3, 1) else date.today().year + 1
        first = date(year, 3, 1)
        dst_sunday = first + timedelta(days=(6 - first.weekday()) % 7 + 7)
        pickup = dst_sunday - timedelta(days=1)
        car = make_car(self.org, daily_rate='100.00', instant=False, policy='flexible', weekend_rate=None)
        self.assertEqual(car.timezone, 'America/Boise')
        self.client.force_authenticate(self.renter)
        quote = self.client.get('/api/bookings/quote/', {
            'vehicle': car.id, 'start_date': str(pickup), 'end_date': str(pickup + timedelta(days=2))}).data
        self.assertEqual(quote['days'], 2)
        self.assertEqual(D(quote['subtotal']), D('200.00'))
        res = self.client.post('/api/bookings/', {
            'vehicle': car.id, 'start_date': str(pickup), 'end_date': str(pickup + timedelta(days=2))}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        booking = Booking.objects.get(pk=res.data['id'])
        local_start = booking.start_at.astimezone(ZoneInfo('America/Boise'))
        local_end = booking.end_at.astimezone(ZoneInfo('America/Boise'))
        self.assertEqual((local_start.hour, local_end.hour), (10, 10))  # still 10:00 after the change
        self.assertEqual((booking.end_at - booking.start_at), timedelta(hours=47))
        self.assertEqual(D(res.data['total_amount']), D(quote['total']))

    def test_today_is_refused_once_pickup_time_has_passed_and_tomorrow_works(self):
        car = make_car(self.org, daily_rate='100.00', instant=False)
        # Pickup hours that include midnight, so the default pickup time can be 00:00.
        type(car).objects.filter(pk=car.pk).update(pickup_hours_start=time(0, 0), pickup_hours_end=time(23, 45))
        today_there = timezone.now().astimezone(ZoneInfo(car.timezone)).date()
        self.client.force_authenticate(self.renter)
        with override_settings(PICKUP_HOUR_LOCAL=0):  # pickup at midnight: today's has always passed
            res = self.client.post('/api/bookings/', {
                'vehicle': car.id, 'start_date': str(today_there), 'end_date': str(today_there + timedelta(days=1))},
                format='json')
            self.assertEqual(res.status_code, 400)
            self.assertIn('Pickup must be in the future', str(res.data))
            res = self.client.post('/api/bookings/', {
                'vehicle': car.id, 'start_date': str(today_there + timedelta(days=1)),
                'end_date': str(today_there + timedelta(days=2))}, format='json')
            self.assertEqual(res.status_code, 201, res.data)

    def test_pickup_an_hour_from_now_with_exact_times_is_allowed(self):
        car = make_car(self.org, daily_rate='100.00', instant=False)
        self.client.force_authenticate(self.renter)
        start = timezone.now() + timedelta(hours=1)
        res = self.client.post('/api/bookings/', {
            'vehicle': car.id, 'start_at': start.isoformat(), 'end_at': (start + timedelta(days=1)).isoformat()},
            format='json')
        self.assertEqual(res.status_code, 201, res.data)


class SimultaneousBookingTests(TransactionTestCase):
    """Two people press Book on the same days at the same moment: only one booking holds them."""

    def test_only_one_of_two_simultaneous_bookings_holds_the_days(self):
        owner, org, car = owner_with_car(daily_rate='100.00', instant=True)
        renters = [make_user(), make_user()]
        start = days_from_now(30)
        end = start + timedelta(days=3)
        barrier = threading.Barrier(2)
        results = []

        def attempt(user):
            try:
                barrier.wait(timeout=10)
                create_booking(user=user, vehicle=car, start_at=start, end_at=end)
                results.append('booked')
            except BookingError as exc:
                results.append(str(exc))
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt, args=(r,)) for r in renters]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(sorted(results)[1], 'booked', results)
        self.assertEqual(results.count('booked'), 1, results)
        refused = [r for r in results if r != 'booked'][0]
        self.assertIn('already booked', refused)
        self.assertEqual(Booking.objects.filter(vehicle=car).count(), 1)
