"""Late-booking and trip wording: a pickup under the deposit lead time says the hold is now and what canceling
returns (from the real policy); a trip days away says when the deposit is held, not that it cannot start."""

from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from bookings.policy import late_pickup_text
from bookings.pricing import compute_quote
from trips.tests import TrustBase


class LatePickupTextTests(TrustBase):
    def test_flexible_under_24_hours_holds_now_and_returns_half(self):
        now = timezone.now()
        text = late_pickup_text(policy='flexible', start_at=now + timedelta(hours=5), currency='USD',
                                deposit=Decimal('500'), now=now)
        self.assertIn('less than 24 hours', text)
        self.assertIn('$500 deposit', text)
        self.assertIn('now', text)
        self.assertIn('50%', text)
        self.assertNotIn('full refund', text.lower())

    def test_strict_under_24_hours_says_no_refund_not_fifty(self):
        now = timezone.now()
        text = late_pickup_text(policy='strict', start_at=now + timedelta(hours=5), currency='USD',
                                deposit=Decimal('500'), now=now)
        self.assertIn('no refund', text.lower())
        self.assertNotIn('50%', text)

    def test_empty_when_far_away_or_past_and_without_deposit_clause_when_none(self):
        now = timezone.now()
        self.assertEqual(late_pickup_text(policy='flexible', start_at=now + timedelta(days=3), currency='USD',
                                          deposit=Decimal('500'), now=now), '')
        self.assertEqual(late_pickup_text(policy='flexible', start_at=now - timedelta(hours=1), currency='USD',
                                          deposit=Decimal('500'), now=now), '')
        text = late_pickup_text(policy='flexible', start_at=now + timedelta(hours=5), currency='USD',
                                deposit=Decimal('0'), now=now)
        self.assertIn('50%', text)
        self.assertNotIn('deposit', text)

    def test_quote_and_booking_carry_the_line_only_for_a_late_pickup(self):
        self.car.security_deposit = Decimal('300')
        self.car.save()
        soon = timezone.now() + timedelta(hours=6)
        quote = compute_quote(vehicle=self.car, start_at=soon, end_at=soon + timedelta(days=1))
        self.assertIn('50%', quote.public_dict()['late_pickup_text'])
        later = timezone.now() + timedelta(days=4)
        quote = compute_quote(vehicle=self.car, start_at=later, end_at=later + timedelta(days=1))
        self.assertEqual(quote.public_dict()['late_pickup_text'], '')

        booking = self.book()
        self.client.force_authenticate(self.renter)
        url = reverse('booking-detail', args=[booking.id])
        self.assertEqual(self.client.get(url).data['late_pickup_text'], '')
        type(booking).objects.filter(pk=booking.pk).update(start_at=soon, end_at=soon + timedelta(days=1))
        data = self.client.get(url).data
        self.assertIn('50%', data['late_pickup_text'])
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(url).data['late_pickup_text'], '')


class DepositStepWordsTests(TrustBase):
    def steps(self, booking):
        self.client.force_authenticate(self.renter)
        return self.client.get(reverse('booking-detail', args=[booking.id])).data['trip_steps']

    def test_trip_days_away_says_when_the_deposit_is_held(self):
        self.car.security_deposit = Decimal('300')
        self.car.save()
        booking = self.book(start_days=5)
        self.pay(booking)
        booking.refresh_from_db()
        note = self.steps(booking)['pickup']['deposit_note']
        self.assertTrue(note.startswith('We hold the deposit on '), note)
        self.assertNotIn('cannot start', note)

    def test_deposit_note_is_empty_once_held_or_when_no_deposit(self):
        booking = self.book(start_days=5)
        self.pay(booking)
        self.assertEqual(self.steps(booking)['pickup']['deposit_note'], '')


class LateDepositTextTests(TrustBase):
    def test_deposit_text_for_a_close_pickup_says_now_not_a_past_date(self):
        self.car.security_deposit = Decimal('300')
        self.car.save()
        booking = self.book()
        soon = timezone.now() + timedelta(hours=6)
        type(booking).objects.filter(pk=booking.pk).update(start_at=soon, end_at=soon + timedelta(days=1))
        self.client.force_authenticate(self.renter)
        text = self.client.get(reverse('booking-detail', args=[booking.id])).data['deposit_text']
        self.assertIn('now', text)
        self.assertNotIn('hours before pickup', text)
