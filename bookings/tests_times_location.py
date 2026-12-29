"""Pickup times, the turnaround gap, taken dates, nearest free dates, other cars, distances and address privacy."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from bookings.availability import day_states, free_alternatives, nearest_windows
from bookings.models import Booking
from bookings.pricing import compute_quote, rental_days
from vrcrides.testing import make_car, make_org, make_user

BOISE = ZoneInfo('America/Boise')


def local(day, hh, mm=0):
    return datetime.combine(day, time(hh, mm), tzinfo=BOISE)


def held(car, start, end, user=None):
    return Booking.objects.create(user=user or make_user(), vehicle=car, start_at=start, end_at=end,
                                  status=Booking.Status.CONFIRMED, currency='USD', days=1,
                                  daily_rate=Decimal('100'), subtotal=Decimal('100'), total_amount=Decimal('100'))


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = make_user()
        self.org = make_org(self.owner)
        self.car = make_car(self.org, timezone='America/Boise', daily_rate='100.00', city='Boise', state='ID',
                            approx_latitude=Decimal('43.62'), approx_longitude=Decimal('-116.20'),
                            location_precision='postal', address_line='12 Secret Lane', postal_code='83702',
                            pickup_instructions='Ring the bell')
        self.day = (timezone.now().astimezone(BOISE) + timedelta(days=30)).date()
        self.client = APIClient()

    def checkout(self, **params):
        base = {'vehicle': self.car.id, 'start_date': self.day.isoformat(),
                'end_date': (self.day + timedelta(days=2)).isoformat()}
        base.update(params)
        return self.client.get('/api/checkout/', base)


class DayCountingTests(TestCase):
    def test_each_started_24_hours_is_one_day(self):
        d = date(2027, 6, 1)
        self.assertEqual(rental_days(local(d, 10), local(d + timedelta(days=1), 10), BOISE), 1)
        self.assertEqual(rental_days(local(d, 10), local(d + timedelta(days=1), 10, 15), BOISE), 2)
        self.assertEqual(rental_days(local(d, 10), local(d, 14), BOISE), 1)

    def test_clock_changes_never_add_or_remove_a_day(self):
        fall = date(2027, 11, 6)  # clocks go back on Nov 7, 2027 (a 25-hour day)
        self.assertEqual(rental_days(local(fall, 10), local(fall + timedelta(days=1), 10), BOISE), 1)
        self.assertEqual(rental_days(local(fall, 10), local(fall + timedelta(days=2), 10), BOISE), 2)
        spring = date(2027, 3, 13)  # clocks go forward on Mar 14, 2027 (a 23-hour day)
        self.assertEqual(rental_days(local(spring, 10), local(spring + timedelta(days=1), 10), BOISE), 1)

    def test_quote_explains_the_day_rule(self):
        car = make_car(make_org(make_user()), timezone='America/Boise', daily_rate='100.00')
        d = date(2027, 6, 1)
        q = compute_quote(vehicle=car, start_at=local(d, 10), end_at=local(d + timedelta(days=1), 12))
        self.assertEqual(q.days, 2)
        self.assertEqual(q.day_rule_text, 'Each started 24 hours counts as one day.')


class PickupHoursTests(Base):
    def test_times_are_used_and_shown(self):
        r = self.checkout(start_time='14:30', end_time='11:00')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['start_time_text'], '2:30 PM')
        self.assertEqual(r.data['end_time_text'], '11:00 AM')
        self.assertIn('2:30 PM, Mountain time', r.data['pickup_text'])
        self.assertEqual(r.data['quote']['days'], 2)  # 44.5 hours

    def test_outside_pickup_hours_or_off_the_quarter_is_refused(self):
        r = self.checkout(start_time='08:00')
        self.assertEqual(r.status_code, 400)
        self.assertIn('9:00 AM to 6:00 PM', str(r.data))
        self.assertEqual(self.checkout(end_time='18:30').status_code, 400)
        self.assertEqual(self.checkout(start_time='10:10').status_code, 400)

    def test_owner_hours_change_what_is_allowed(self):
        type(self.car).objects.filter(pk=self.car.pk).update(pickup_hours_start=time(7, 0))
        self.assertEqual(self.checkout(start_time='07:30').status_code, 200)

    def test_dates_only_keep_the_old_10_am_time(self):
        r = self.checkout()
        self.assertEqual(r.data['start_time_text'], '10:00 AM')

    def test_owner_sets_hours_and_gap_with_checks(self):
        self.client.force_authenticate(self.owner)
        url = f'/api/vehicles/{self.car.id}/'
        r = self.client.patch(url, {'pickup_hours_start': '08:00', 'pickup_hours_end': '20:00',
                                    'turnaround_hours': 3}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['pickup_hours'], {'start': '08:00', 'end': '20:00'})
        self.assertEqual(r.data['turnaround_hours'], 3)
        self.assertEqual(self.client.patch(url, {'pickup_hours_end': '07:00'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(url, {'pickup_hours_start': '08:10'}, format='json').status_code, 400)

    def test_defaults_are_9_to_6_and_a_2_hour_gap(self):
        r = self.client.get(f'/api/vehicles/{self.car.id}/')
        self.assertEqual(r.data['pickup_hours'], {'start': '09:00', 'end': '18:00'})
        self.assertEqual(r.data['turnaround_hours'], 2)


class TurnaroundAndTakenTests(Base):
    def test_gap_between_trips_is_kept(self):
        held(self.car, local(self.day, 10), local(self.day + timedelta(days=1), 14))
        nxt = self.day + timedelta(days=1)
        r = self.checkout(start_date=nxt.isoformat(), start_time='15:00',
                          end_date=(nxt + timedelta(days=1)).isoformat())
        self.assertFalse(r.data['available'])
        r = self.checkout(start_date=nxt.isoformat(), start_time='16:00',
                          end_date=(nxt + timedelta(days=1)).isoformat())
        self.assertTrue(r.data['available'], r.data['problems'])

    def test_the_answer_says_whether_the_time_is_taken(self):
        # Live QA, Dec 2026: a pickup time already past showed "These dates are taken".
        held(self.car, local(self.day, 10), local(self.day + timedelta(days=1), 14))
        r = self.checkout(start_date=self.day.isoformat(), start_time='11:00',
                          end_date=(self.day + timedelta(days=1)).isoformat())
        self.assertTrue(r.data['taken'])
        today = timezone.localdate(timezone=ZoneInfo(self.car.timezone))
        r = self.checkout(start_date=(today - timedelta(days=1)).isoformat(), start_time='10:00',
                          end_date=(today + timedelta(days=1)).isoformat())
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn('Pickup must be in the future.', r.data['problems'])
        self.assertFalse(r.data['taken'])

    def test_booking_inside_the_gap_is_refused(self):
        from bookings.services import BookingError, create_booking

        held(self.car, local(self.day, 10), local(self.day + timedelta(days=1), 14))
        with self.assertRaises(BookingError):
            create_booking(user=make_user(), vehicle=self.car, start_at=local(self.day + timedelta(days=1), 15),
                           end_at=local(self.day + timedelta(days=2), 10))

    def test_existing_back_to_back_bookings_stay_valid(self):
        """The gap applies to new bookings; trips booked before keep their times."""
        a = held(self.car, local(self.day, 10), local(self.day + timedelta(days=1), 10))
        b = held(self.car, local(self.day + timedelta(days=1), 10), local(self.day + timedelta(days=2), 10))
        self.assertEqual(Booking.objects.filter(pk__in=[a.pk, b.pk]).count(), 2)

    def test_calendar_marks_taken_and_partial_days(self):
        held(self.car, local(self.day, 12), local(self.day + timedelta(days=2), 12))
        _, states = day_states(self.car, self.day, self.day + timedelta(days=4))
        self.assertEqual(states[self.day.isoformat()], 'partial')
        self.assertEqual(states[(self.day + timedelta(days=1)).isoformat()], 'taken')
        self.assertEqual(states[(self.day + timedelta(days=2)).isoformat()], 'partial')
        self.assertNotIn((self.day + timedelta(days=4)).isoformat(), states)

    def test_availability_endpoint_shows_busy_times_with_the_gap_and_no_booking_details(self):
        held(self.car, local(self.day, 12), local(self.day + timedelta(days=1), 12))
        r = self.client.get(f'/api/vehicles/{self.car.id}/availability/',
                            {'from': self.day.isoformat(), 'to': (self.day + timedelta(days=3)).isoformat()})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['busy'][0]['start'], local(self.day, 10).isoformat())  # 2-hour gap before
        self.assertEqual(set(r.data['busy'][0]), {'start', 'end'})
        self.assertEqual(r.data['days'][self.day.isoformat()], 'partial')

    def test_a_day_whose_pickup_hours_are_over_is_closed_not_booked(self):
        """After today's pickup hours a free car must not show today as booked: it is closed, not taken."""
        from unittest import mock

        evening = local(self.day, 20)  # after the 18:00 close, nothing booked
        with mock.patch('django.utils.timezone.now', return_value=evening):
            _, states = day_states(self.car, self.day, self.day + timedelta(days=1))
        self.assertEqual(states[self.day.isoformat()], 'closed')
        self.assertNotIn((self.day + timedelta(days=1)).isoformat(), states)

    def test_owner_block_takes_whole_days(self):
        from bookings.models import BlockedDate

        BlockedDate.objects.create(vehicle=self.car, start_date=self.day, end_date=self.day)
        _, states = day_states(self.car, self.day, self.day)
        self.assertEqual(states[self.day.isoformat()], 'taken')


class SuggestionTests(Base):
    def setUp(self):
        super().setUp()
        held(self.car, local(self.day, 10), local(self.day + timedelta(days=2), 10))

    def test_nearest_free_dates_before_and_after_same_length(self):
        r = self.checkout()
        self.assertFalse(r.data['available'])
        windows = {w['when']: w for w in r.data['nearest']}
        self.assertEqual(set(windows), {'before', 'after'})
        after = windows['after']
        self.assertEqual(after['start_time'], '10:00')
        length = date.fromisoformat(after['end_date']) - date.fromisoformat(after['start_date'])
        self.assertEqual(length, timedelta(days=2))
        # The window it suggests is really free: choosing it works.
        r2 = self.checkout(start_date=after['start_date'], end_date=after['end_date'], start_time='10:00',
                           end_time='10:00')
        self.assertTrue(r2.data['available'], r2.data['problems'])

    def test_no_before_window_in_the_past(self):
        type(self.car).objects.filter(pk=self.car.pk).update()
        windows = nearest_windows(self.car, timezone.now() + timedelta(hours=1), timezone.now() + timedelta(days=1))
        self.assertTrue(all(w['when'] == 'after' for w in windows))

    def test_other_cars_free_at_those_times_nearest_first_with_price(self):
        far = make_car(self.org, timezone='America/Boise', city='Twin Falls', approx_latitude=Decimal('42.56'),
                       approx_longitude=Decimal('-114.46'), daily_rate='150.00')
        near = make_car(self.org, timezone='America/Boise', city='Meridian', approx_latitude=Decimal('43.61'),
                        approx_longitude=Decimal('-116.39'), daily_rate='120.00')
        busy = make_car(self.org, timezone='America/Boise', city='Nampa', approx_latitude=Decimal('43.58'),
                        approx_longitude=Decimal('-116.56'))
        held(busy, local(self.day, 9), local(self.day + timedelta(days=3), 9))
        early = make_car(self.org, timezone='America/Boise', city='Eagle', approx_latitude=Decimal('43.70'),
                         approx_longitude=Decimal('-116.35'))
        type(early).objects.filter(pk=early.pk).update(pickup_hours_start=time(11, 0))  # 10:00 is outside its hours
        r = self.checkout()
        ids = [c['id'] for c in r.data['alternatives']]
        self.assertEqual(ids[:2], [near.id, far.id])
        self.assertNotIn(busy.id, ids)
        self.assertNotIn(early.id, ids)
        self.assertNotIn(self.car.id, ids)
        first = r.data['alternatives'][0]
        self.assertEqual(first['total'], '240.00')
        self.assertTrue(first['distance_text'].endswith('from this car'))
        self.assertNotIn('address_line', first)

    def test_a_fully_booked_car_costs_a_few_queries_not_hundreds(self):
        # Booked every other two days for four months: the search walks far but reads the database once.
        for n in range(3, 120, 2):
            held(self.car, local(self.day + timedelta(days=n), 9), local(self.day + timedelta(days=n + 1), 17))
        start, end = local(self.day, 10), local(self.day + timedelta(days=2), 10)
        with self.assertNumQueries(2):
            nearest_windows(self.car, start, end)

    def test_other_cars_are_checked_with_a_fixed_number_of_queries(self):
        for n in range(12):
            make_car(self.org, timezone='America/Boise', city='Boise', daily_rate='90.00',
                     approx_latitude=Decimal('43.6'), approx_longitude=Decimal('-116.2'))
        start, end = local(self.day, 10), local(self.day + timedelta(days=2), 10)
        free_alternatives(self.car, start, end)  # warm any one-time lookups
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            free_alternatives(self.car, start, end)
        self.assertLessEqual(len(ctx.captured_queries), 12, f"{len(ctx.captured_queries)} queries for 12 cars")

    def test_free_time_has_no_suggestions(self):
        r = self.checkout(start_date=(self.day + timedelta(days=10)).isoformat(),
                          end_date=(self.day + timedelta(days=12)).isoformat())
        self.assertTrue(r.data['available'])
        self.assertEqual((r.data['nearest'], r.data['alternatives']), ([], []))


class OldAppSlotsTests(Base):
    """available_slots (used by older apps) only suggests ranges that really can be booked, gap included."""

    def test_every_suggested_range_can_be_booked(self):
        held(self.car, local(self.day + timedelta(days=3), 10), local(self.day + timedelta(days=5), 10))
        slots = self.client.get(f'/api/vehicles/{self.car.id}/available_slots/',
                                {'after': self.day.isoformat(), 'slot_days': 3, 'limit': 4}).data
        self.assertTrue(slots)
        for slot in slots:
            r = self.checkout(start_date=slot['start_date'], end_date=slot['end_date'])
            self.assertTrue(r.data['available'], (slot, r.data.get('problems')))


class LocationTests(Base):
    def test_public_car_shows_area_not_address(self):
        r = self.client.get(f'/api/vehicles/{self.car.id}/')
        text = str(r.data)
        self.assertNotIn('Secret Lane', text)
        self.assertNotIn('83702', text)
        self.assertNotIn('Ring the bell', text)
        self.assertEqual(r.data['area'], {'lat': 43.62, 'lng': -116.2, 'radius_m': 2500, 'exact': False})
        self.assertIsNone(r.data['public_address'])

    def test_owner_may_show_a_business_address(self):
        type(self.car).objects.filter(pk=self.car.pk).update(
            show_exact_address=True, exact_latitude=Decimal('43.61234'), exact_longitude=Decimal('-116.20123'))
        r = self.client.get(f'/api/vehicles/{self.car.id}/')
        self.assertEqual(r.data['public_address'], '12 Secret Lane, Boise, ID')
        self.assertTrue(r.data['area']['exact'])

    def test_show_exact_address_is_off_by_default(self):
        self.assertFalse(make_car(self.org).show_exact_address)

    def test_distance_from_the_person_in_miles_or_km_and_nearest_first(self):
        ca_org = make_org(make_user(country='CA'), country='CA')
        toronto = make_car(ca_org, country='CA', approx_latitude=Decimal('43.65'), approx_longitude=Decimal('-79.38'))
        r = self.client.get('/api/vehicles/', {'lat': '43.70', 'lng': '-116.35', 'ordering': 'nearest'})
        rows = r.data['results'] if isinstance(r.data, dict) else r.data
        by_id = {row['id']: row for row in rows}
        self.assertEqual(rows[0]['id'], self.car.id)
        self.assertRegex(by_id[self.car.id]['distance_text'], r'^\d+ miles from you$')
        # The unit follows where the person is: someone in Idaho reads miles, also for a car in Canada.
        self.assertRegex(by_id[toronto.id]['distance_text'], r'^[\d,]+ miles from you$')
        # Someone in Canada reads km, also for a car in the US.
        r = self.client.get('/api/vehicles/', {'from_near': 'M5V', 'ordering': 'nearest'})
        rows = r.data['results'] if isinstance(r.data, dict) else r.data
        by_id = {row['id']: row for row in rows}
        self.assertRegex(by_id[self.car.id]['distance_text'], r'^[\d,]+ km from you$')
        # A car's own page reads in one unit, the unit of the car's country, whoever looks (a Canadian car: km).
        r = self.client.get(f'/api/vehicles/{toronto.id}/', {'from_near': '83702'})
        self.assertRegex(r.data['distance_text'], r'^[\d,]+ km from you$')

    def test_remembered_place_only_adds_distances(self):
        far = make_car(make_org(make_user()), city='Miami', state='FL', approx_latitude=Decimal('25.76'),
                       approx_longitude=Decimal('-80.19'))
        r = self.client.get('/api/vehicles/', {'from_near': 'Boise, ID', 'ordering': 'nearest'})
        rows = r.data['results'] if isinstance(r.data, dict) else r.data
        ids = [row['id'] for row in rows]
        self.assertIn(far.id, ids)  # not filtered out
        self.assertEqual(ids[0], self.car.id)
        self.assertTrue(rows[0]['distance_text'].endswith('from you'))

    def test_postal_area_is_used_when_it_matches_the_town(self):
        from vrcrides.geocoding import _table_with_precision

        found = _table_with_precision('US', 'Boise', 'ID', '83702')
        self.assertEqual(found[2], 'postal')
        # A ZIP from another state does not move the car there.
        found = _table_with_precision('US', 'Boise', 'ID', '10001')
        self.assertEqual(found[2], 'town')


class DemoLocationTests(TestCase):
    """QA's demo cars sit in a real ZIP or postal area of their own city (not Boise's), with a neighborhood."""

    def test_every_demo_car_gets_a_postal_area_in_its_own_city_and_a_neighborhood(self):
        import json
        from pathlib import Path

        from accounts.management.commands.seed_demo_data import pickup_details
        from vrcrides.geocoding import _table_with_precision

        manifest = Path(__file__).resolve().parent.parent / 'accounts/management/commands/demo_photos/manifest.json'
        raw = json.loads(manifest.read_text(encoding='utf-8'))
        entries = raw if isinstance(raw, list) else raw.get('vehicles') or raw.get('entries') or list(raw.values())[0]
        for e in entries:
            details = pickup_details(e)
            found = _table_with_precision(e['country'], e['city'], e['region'], details['postal_code'])
            self.assertEqual(found and found[2], 'postal', (e['slug'], e['city'], details['postal_code']))
            self.assertTrue(details.get('neighborhood'), e['slug'])


class TripDetailsTests(Base):
    def setUp(self):
        super().setUp()
        self.renter = make_user()
        self.booking = Booking.objects.create(
            user=self.renter, vehicle=self.car, start_at=local(self.day, 10), end_at=local(self.day, 16),
            status=Booking.Status.AWAITING_PAYMENT, currency='USD', days=1, daily_rate=Decimal('100'),
            subtotal=Decimal('100'), total_amount=Decimal('100'), deposit_amount=Decimal('500'),
            instant_book=True)
        self.client.force_authenticate(self.renter)

    def get(self):
        return self.client.get(f'/api/bookings/{self.booking.id}/').data

    def set(self, **fields):
        Booking.objects.filter(pk=self.booking.pk).update(**fields)

    def test_pickup_details_only_while_confirmed(self):
        self.assertIsNone(self.get()['pickup'])
        self.set(status=Booking.Status.HELD)
        self.assertIsNone(self.get()['pickup'])
        self.set(status=Booking.Status.CONFIRMED)
        pickup = self.get()['pickup']
        self.assertIn('12 Secret Lane', pickup['address'])
        self.assertTrue(pickup['map_url'].startswith('https://www.google.com/maps/'))
        self.assertEqual(pickup['notes'], 'Ring the bell')
        self.assertEqual(pickup['owner_name'], self.owner.display_name)
        self.set(status=Booking.Status.CANCELLED)
        self.assertIsNone(self.get()['pickup'])

    def test_approved_by_says_owner_only_when_an_owner_did(self):
        self.assertIsNone(self.get()['approved_by'])
        self.set(owner_approved_at=timezone.now())
        self.assertEqual(self.get()['approved_by'], 'instant')
        self.set(instant_book=False, accepted_at=timezone.now())
        self.assertEqual(self.get()['approved_by'], 'owner')

    def test_deposit_text_follows_the_hold(self):
        from payments.models import Deposit

        data = self.get()
        self.assertEqual(data['deposit_state'], 'will_hold')
        self.assertIn('$500 deposit', data['deposit_text'])
        dep = Deposit.objects.create(user=self.renter, booking=self.booking, amount=Decimal('500'),
                                     status=Deposit.Status.AUTHORIZED)
        self.assertEqual(self.get()['deposit_state'], 'held')
        Deposit.objects.filter(pk=dep.pk).update(status=Deposit.Status.RELEASED)
        self.assertEqual(self.get()['deposit_state'], 'released')
        Deposit.objects.filter(pk=dep.pk).update(status=Deposit.Status.CANCELED)
        self.set(status=Booking.Status.CANCELLED)
        data = self.get()
        self.assertEqual((data['deposit_state'], data['deposit_text']), ('none', 'No deposit is held.'))

    def test_deposit_text_speaks_to_the_viewer(self):
        """The renter reads 'your card'; the owner reads 'the renter's card', never 'your card'."""
        from payments.models import Deposit

        self.assertIn('on your card', self.get()['deposit_text'])
        self.client.force_authenticate(self.owner)
        self.assertIn("on the renter's card", self.get()['deposit_text'])
        self.assertNotIn('your card', self.get()['deposit_text'])
        dep = Deposit.objects.create(user=self.renter, booking=self.booking, amount=Decimal('500'),
                                     status=Deposit.Status.AUTHORIZED)
        self.assertIn("held on the renter's card", self.get()['deposit_text'])
        Deposit.objects.filter(pk=dep.pk).update(status=Deposit.Status.RELEASED)
        self.assertNotIn('Your bank', self.get()['deposit_text'])

    def test_times_are_shown(self):
        data = self.get()
        self.assertEqual((data['start_time_text'], data['end_time_text']), ('10:00 AM', '4:00 PM'))
