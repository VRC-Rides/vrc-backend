"""Back from the card step (2026-12-29 finishing round): the person's own unpaid booking never makes their dates
"taken" for them, continuing returns to the same booking, changed dates release the old hold, and everyone else
still sees the dates taken without learning whose booking it is."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient

from bookings.models import Booking
from bookings.services import create_booking
from vrcrides.testing import days_from_now, make_user, owner_with_car


class BackFromCardTests(TestCase):
    def setUp(self):
        _, _, self.car = owner_with_car(instant=True)
        self.renter = make_user()
        self.start, self.end = days_from_now(5), days_from_now(7)

    def checkout(self, user=None, start=None, end=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client.get('/api/checkout/', {
            'vehicle': self.car.id, 'start_date': (start or self.start).date().isoformat(),
            'end_date': (end or self.end).date().isoformat()}).data

    def book(self, start=None, end=None):
        s, e = start or self.start, end or self.end
        info = self.checkout(self.renter, s, e)
        return create_booking(user=self.renter, vehicle=self.car, start_at=parse_datetime(info['start_at']),
                              end_at=parse_datetime(info['end_at']))

    def test_own_unpaid_booking_does_not_make_the_dates_taken_for_them(self):
        booking = self.book()
        info = self.checkout(self.renter)
        self.assertTrue(info['available'], info['problems'])
        self.assertEqual(info['own_booking']['id'], booking.id)

    def test_everyone_else_still_sees_the_dates_taken_and_not_whose(self):
        self.book()
        for who in (None, make_user()):
            info = self.checkout(who)
            self.assertFalse(info['available'])
            self.assertIsNone(info['own_booking'])
            self.assertNotIn(self.renter.email, str(info))
            self.assertNotIn(self.renter.first_name or '@@', str(info))

    def test_continuing_returns_the_same_booking_and_timer(self):
        first = self.book()
        again = self.book()
        self.assertEqual(again.id, first.id)
        self.assertEqual(again.expires_at, first.expires_at)
        self.assertEqual(Booking.objects.filter(user=self.renter).count(), 1)

    def test_changed_dates_release_the_old_hold(self):
        first = self.book()
        second = self.book(days_from_now(6), days_from_now(8))
        self.assertNotEqual(second.id, first.id)
        first.refresh_from_db()
        self.assertEqual(first.status, Booking.Status.CANCELLED)

    def test_after_the_time_ran_out_the_old_booking_is_not_reused(self):
        first = self.book()
        Booking.objects.filter(pk=first.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        info = self.checkout(self.renter)
        self.assertIsNone(info['own_booking'])
