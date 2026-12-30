"""What needs me now (/api/me/todo/), the owner calendar, and photo reorder."""

from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from assets.models import Vehicle, VehicleImage
from bookings.models import BlockedDate, Booking
from bookings.services import create_booking
from marketplace.models import Offer, SaleListing, SaleListingImage
from messaging.models import Conversation, Message
from trips.models import DamageClaim
from vrcrides.testing import days_from_now, make_car, make_org, make_user, owner_with_car


def kinds(response):
    return [i['kind'] for i in response.data['items']]


def item(response, kind):
    return next(i for i in response.data['items'] if i['kind'] == kind)


class TodoTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car(instant=False)
        self.renter = make_user(first_name='Riley')

    def book(self, **kw):
        """A request-to-book whose card is held: it waits for the owner (card hold, 2026-12-28)."""
        start = kw.pop('start', days_from_now(10))
        booking = create_booking(user=self.renter, vehicle=self.car, start_at=start,
                                 end_at=start + timedelta(days=kw.pop('days', 2)))
        if not self.car.instant_book:
            Booking.objects.filter(pk=booking.pk).update(status='held', expires_at=timezone.now() + timedelta(hours=24))
            booking.refresh_from_db()
        return booking

    def get(self, user):
        self.client.force_authenticate(user)
        return self.client.get('/api/me/todo/')

    def test_requires_sign_in(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get('/api/me/todo/').status_code, 401)

    def test_nothing_to_do_returns_empty_list(self):
        res = self.get(make_user())
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['items'], [])

    def test_owner_sees_request_renter_does_not(self):
        booking = self.book()
        self.assertEqual(booking.status, 'held')
        owner_res = self.get(self.owner)
        row = item(owner_res, 'booking_request')
        self.assertEqual(row['count'], 1)
        self.assertEqual(row['ids'], [booking.pk])
        self.assertEqual(row['web_path'], f'/dashboard/bookings/{booking.pk}')
        self.assertEqual(row['app_path'], f'/booking/{booking.pk}')
        self.assertIn('due_at', row)
        # The deadline in the car's own time with the zone named, never the phone's or browser's zone.
        from bookings.services import local_time_text

        self.assertEqual(row['due_text'], local_time_text(booking.vehicle, booking.expires_at))
        self.assertRegex(row['due_text'], r', [A-Z][a-z]+ time$')
        self.assertNotIn('booking_request', kinds(self.get(self.renter)))
        self.assertNotIn('booking_request', kinds(self.get(make_user())))

    def test_several_requests_point_to_the_list_and_zero_kinds_are_left_out(self):
        self.book(start=days_from_now(10))
        self.book(start=days_from_now(20))
        res = self.get(self.owner)
        row = item(res, 'booking_request')
        self.assertEqual(row['count'], 2)
        self.assertEqual(row['label'], '2 booking requests to answer')
        self.assertEqual(row['web_path'], '/dashboard/renting?as=owner')
        self.assertTrue(all(i['count'] > 0 for i in res.data['items']))
        self.assertNotIn('payment_due', kinds(res))

    def test_priority_order(self):
        self.book(start=days_from_now(10))
        paid = self.book(start=days_from_now(20))
        Booking.objects.filter(pk=paid.pk).update(status='awaiting_payment', expires_at=days_from_now(1))
        # The renter has a payment due and an unread message; the owner a request.
        conv = Conversation.objects.create(booking=paid)
        conv.participants.add(self.owner, self.renter)
        Message.objects.create(conversation=conv, sender=self.owner, body='Hello')
        self.assertEqual(kinds(self.get(self.renter)), ['payment_due', 'unread_messages'])
        owner_kinds = kinds(self.get(self.owner))
        self.assertEqual(owner_kinds[0], 'booking_request')

    def test_payment_due_unread_and_review(self):
        booking = self.book()
        Booking.objects.filter(pk=booking.pk).update(status='awaiting_payment', expires_at=days_from_now(1))
        row = item(self.get(self.renter), 'payment_due')
        self.assertEqual(row['ids'], [booking.pk])
        Booking.objects.filter(pk=booking.pk).update(
            status='completed', completed_at=timezone.now() - timedelta(days=2), expires_at=None)
        res = self.get(self.renter)
        self.assertEqual(item(res, 'review_to_write')['ids'], [booking.pk])
        self.assertIn('review_to_write', kinds(self.get(self.owner)))
        from trips.models import Review

        Review.objects.create(booking=booking, author=self.renter, subject=self.owner,
                              direction='renter_to_owner', rating=5)
        self.assertNotIn('review_to_write', kinds(self.get(self.renter)))

    def test_trip_starting_and_check_in(self):
        booking = self.book(start=days_from_now(0, 5))
        Booking.objects.filter(pk=booking.pk).update(status='confirmed')
        res = self.get(self.renter)
        self.assertIn('trip_starting', kinds(res))
        self.assertNotIn('check_in_needed', kinds(res))  # the pickup check opens 2 hours before
        self.assertIn('trip_starting', kinds(self.get(self.owner)))
        Booking.objects.filter(pk=booking.pk).update(start_at=timezone.now() + timedelta(hours=1),
                                                     end_at=booking.end_at)
        self.assertIn('check_in_needed', kinds(self.get(self.renter)))
        self.assertIn('check_in_needed', kinds(self.get(self.owner)))

    def test_claim_license_and_payouts(self):
        booking = self.book()
        Booking.objects.filter(pk=booking.pk).update(status='completed', completed_at=timezone.now())
        DamageClaim.objects.create(booking=booking, opened_by=self.owner, description='Dent', amount_requested='50')
        self.assertEqual(item(self.get(self.renter), 'claim_to_answer')['count'], 1)
        self.assertNotIn('claim_to_answer', kinds(self.get(self.owner)))
        # Self-drive request without a licence.
        Vehicle.objects.filter(pk=self.car.pk).update(drive_mode='self_drive')
        other = self.book(start=days_from_now(30))
        self.assertEqual(other.status, 'held')
        self.assertIn('license_needed', kinds(self.get(self.renter)))
        # Owner without payouts.
        weak_owner = make_user()
        weak_org = make_org(weak_owner, payouts=False)
        make_car(weak_org)
        row = item(self.get(weak_owner), 'payouts_setup')
        self.assertEqual(row['web_path'], '/dashboard/payouts')

    def test_offers_and_counters(self):
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1970, make='Ford',
                                             model='Mustang', trim='Mach 1', title='1970 Ford Mustang Mach 1',
                                             asking_price='20000', status='active')
        buyer = make_user()
        offer = Offer.objects.create(listing=listing, buyer=buyer, made_by='buyer', amount='18000', currency='USD',
                                     expires_at=days_from_now(2))
        row = item(self.get(self.owner), 'offer_to_answer')
        self.assertEqual(row['web_path'], f'/dashboard/selling/{listing.pk}')
        self.assertEqual(row['app_path'], '/sell')  # the app answers offers on its Sell tab
        self.assertEqual(row['label'], '1 offer to answer: 1970 Ford Mustang Mach 1, $18,000')
        self.assertRegex(row['due_text'], r', [A-Z][a-z]+ time$')  # a listing with no rental car still names a zone
        self.assertNotIn('offer_to_answer', kinds(self.get(buyer)))
        Offer.objects.filter(pk=offer.pk).update(made_by='seller')
        self.assertEqual(item(self.get(buyer), 'counter_to_answer')['label'],
                         '1 counter offer to answer: 1970 Ford Mustang Mach 1, $18,000')
        self.assertNotIn('offer_to_answer', kinds(self.get(self.owner)))

    def test_incomplete_drafts_name_what_is_missing(self):
        draft = make_car(self.org, photo=False, is_active=False, year=1966, make='Ford', model='Falcon')
        row = item(self.get(self.owner), 'listing_incomplete')
        self.assertEqual(row['count'], 1)
        self.assertIn('add at least one photo', row['label'])
        self.assertEqual(row['web_path'], f'/dashboard/my-cars/{draft.pk}')
        VehicleImage.objects.create(vehicle=draft, image='vehicles/x.jpg', position=1)
        self.assertNotIn('listing_incomplete', kinds(self.get(self.owner)))
        sale = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1970, make='Ford',
                                          model='Mustang', asking_price='20000')
        row = item(self.get(self.owner), 'listing_incomplete')
        self.assertEqual(row['web_path'], f'/dashboard/selling/{sale.pk}')


    def test_answered_claim_leaves_the_list_and_a_failed_deposit_asks_for_a_card(self):
        from payments.models import Deposit

        booking = self.book()
        Booking.objects.filter(pk=booking.pk).update(status='completed', completed_at=timezone.now())
        claim = DamageClaim.objects.create(booking=booking, opened_by=self.owner, description='Dent',
                                           amount_requested='50')
        self.assertIn('claim_to_answer', kinds(self.get(self.renter)))
        DamageClaim.objects.filter(pk=claim.pk).update(renter_answer='Not me', renter_answered_at=timezone.now())
        self.assertNotIn('claim_to_answer', kinds(self.get(self.renter)))
        other = self.book(start=days_from_now(20))
        Booking.objects.filter(pk=other.pk).update(status='confirmed')
        Deposit.objects.create(user=self.renter, booking=other, amount='300', status=Deposit.Status.FAILED)
        self.assertEqual(item(self.get(self.renter), 'deposit_card_needed')['ids'], [other.pk])
        self.assertNotIn('deposit_card_needed', kinds(self.get(self.owner)))

class OwnerCalendarTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car(instant=False)
        self.renter = make_user(first_name='Riley')
        self.stranger, self.s_org, self.s_car = owner_with_car()
        self.start = days_from_now(5)
        self.booking = create_booking(user=self.renter, vehicle=self.car, start_at=self.start,
                                      end_at=self.start + timedelta(days=2))
        today = timezone.now().date()
        self.block = BlockedDate.objects.create(vehicle=self.car, start_date=today + timedelta(days=20),
                                                end_date=today + timedelta(days=21))
        BlockedDate.objects.create(vehicle=self.s_car, start_date=today + timedelta(days=20),
                                   end_date=today + timedelta(days=21))

    def url(self, days=60):
        today = timezone.now().date()
        return f'/api/vehicles/owner_calendar/?start={today}&end={today + timedelta(days=days)}'

    def test_requires_sign_in(self):
        self.assertEqual(self.client.get(self.url()).status_code, 401)

    def test_owner_sees_own_bookings_and_blocks_only(self):
        self.client.force_authenticate(self.owner)
        res = self.client.get(self.url())
        self.assertEqual(res.status_code, 200)
        self.assertEqual([c['id'] for c in res.data['cars']], [self.car.pk])
        kinds_ = {e['kind'] for e in res.data['entries']}
        self.assertEqual(kinds_, {'booking', 'blocked'})
        booking = next(e for e in res.data['entries'] if e['kind'] == 'booking')
        self.assertEqual(booking['booking_id'], self.booking.pk)
        self.assertEqual(booking['renter_first_name'], 'Riley')
        self.assertEqual(booking['status'], 'awaiting_payment')
        block = next(e for e in res.data['entries'] if e['kind'] == 'blocked')
        self.assertEqual(block['block_id'], self.block.pk)
        self.assertTrue(all(e['vehicle_id'] == self.car.pk for e in res.data['entries']))

    def test_stranger_and_renter_see_nothing_of_it(self):
        self.client.force_authenticate(self.stranger)
        res = self.client.get(self.url())
        self.assertEqual([c['id'] for c in res.data['cars']], [self.s_car.pk])
        self.assertTrue(all(e['vehicle_id'] == self.s_car.pk for e in res.data['entries']))
        self.client.force_authenticate(self.renter)
        res = self.client.get(self.url())
        self.assertEqual(res.data['cars'], [])
        self.assertEqual(res.data['entries'], [])

    def test_range_limits(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(self.url(days=185)).status_code, 200)
        self.assertEqual(self.client.get(self.url(days=186)).status_code, 400)
        self.assertEqual(self.client.get('/api/vehicles/owner_calendar/').status_code, 400)
        self.assertEqual(self.client.get('/api/vehicles/owner_calendar/?start=2027-02-01&end=2027-01-01').status_code,
                         400)

    def test_cancelled_booking_is_not_shown(self):
        Booking.objects.filter(pk=self.booking.pk).update(status='cancelled')
        self.client.force_authenticate(self.owner)
        res = self.client.get(self.url())
        self.assertEqual([e['kind'] for e in res.data['entries']], ['blocked'])


class CalendarVisibilityTests(APITestCase):
    """The busy-days and free-slots answers follow the car page: unlisted cars are not public."""

    def setUp(self):
        self.owner, self.org, self.car = owner_with_car()
        self.admin = make_user(admin=True)
        self.stranger = make_user()

    def off(self):
        Vehicle.objects.filter(pk=self.car.pk).update(is_active=False)

    def test_listed_car_is_public(self):
        for path in ('calendar', 'available_slots'):
            self.assertEqual(self.client.get(f'/api/vehicles/{self.car.pk}/{path}/').status_code, 200)

    def test_unlisted_car_is_hidden_from_the_public_and_strangers(self):
        self.off()
        for path in ('calendar', 'available_slots'):
            url = f'/api/vehicles/{self.car.pk}/{path}/'
            self.assertEqual(self.client.get(url).status_code, 404, path)
            self.client.force_authenticate(self.stranger)
            self.assertEqual(self.client.get(url).status_code, 404, path)
            self.client.force_authenticate(None)

    def test_owner_and_admin_still_see_it(self):
        self.off()
        for user in (self.owner, self.admin):
            self.client.force_authenticate(user)
            for path in ('calendar', 'available_slots'):
                self.assertEqual(self.client.get(f'/api/vehicles/{self.car.pk}/{path}/').status_code, 200)


class PhotoReorderTests(APITestCase):
    def setUp(self):
        self.owner, self.org, self.car = owner_with_car(photo=False)
        self.images = [VehicleImage.objects.create(vehicle=self.car, image=f'vehicles/{i}.jpg', position=i)
                       for i in (1, 2, 3)]
        self.stranger = make_user()
        self.other_car = make_car(make_org(make_user()))
        self.other_image = self.other_car.images.first()
        self.listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1970,
                                                  make='Ford', model='Mustang', asking_price='20000')
        self.sale_images = [SaleListingImage.objects.create(listing=self.listing, image=f'sale/{i}.jpg', position=i)
                            for i in (1, 2, 3)]

    def ids(self, rows):
        return [r['id'] for r in rows]

    def test_owner_reorders_car_photos_and_first_is_cover(self):
        a, b, c = [i.pk for i in self.images]
        self.client.force_authenticate(self.owner)
        res = self.client.post(f'/api/vehicles/{self.car.pk}/images/reorder/', {'order': [c, a, b]}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.ids(res.data), [c, a, b])
        self.assertEqual([r['position'] for r in res.data], [1, 2, 3])
        self.assertEqual(self.car.images.first().pk, c)

    def test_owner_reorders_sale_photos(self):
        a, b, c = [i.pk for i in self.sale_images]
        self.client.force_authenticate(self.owner)
        res = self.client.post(f'/api/sale-listings/{self.listing.pk}/images/reorder/', {'order': [b, c, a]},
                               format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.ids(res.data), [b, c, a])

    def test_stranger_cannot_reorder(self):
        a, b, c = [i.pk for i in self.images]
        self.client.force_authenticate(self.stranger)
        res = self.client.post(f'/api/vehicles/{self.car.pk}/images/reorder/', {'order': [c, b, a]}, format='json')
        self.assertIn(res.status_code, (403, 404))
        res = self.client.post(f'/api/sale-listings/{self.listing.pk}/images/reorder/',
                               {'order': [i.pk for i in reversed(self.sale_images)]}, format='json')
        self.assertIn(res.status_code, (403, 404))
        self.assertEqual([i.pk for i in self.car.images.all()], [a, b, c])
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(f'/api/vehicles/{self.car.pk}/images/reorder/', {'order': []},
                                          format='json').status_code, 401)

    def test_order_must_match_the_listings_own_photos(self):
        a, b, c = [i.pk for i in self.images]
        self.client.force_authenticate(self.owner)
        url = f'/api/vehicles/{self.car.pk}/images/reorder/'
        for bad in ([a, b], [a, b, c, c], [a, b, self.other_image.pk], [a, b, 'x'], 'abc', None):
            res = self.client.post(url, {'order': bad}, format='json')
            self.assertEqual(res.status_code, 400, bad)
        self.assertEqual([i.pk for i in self.car.images.all()], [a, b, c])
        sale_url = f'/api/sale-listings/{self.listing.pk}/images/reorder/'
        res = self.client.post(sale_url, {'order': [self.sale_images[0].pk, self.images[0].pk,
                                                    self.sale_images[2].pk]}, format='json')
        self.assertEqual(res.status_code, 400)
