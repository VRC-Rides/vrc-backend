"""Booking words: each side reads its own sentence, the decline reason reaches the renter, nothing is shown as
due after an end, deadlines carry the time zone, the booking message lands in Messages, and the owner sees a
safe renter summary before answering."""

from django.urls import reverse

from bookings.services import cancel_booking, decline_request
from messaging.models import Conversation, Message
from trips.tests import TrustBase


class BookingWordsTests(TrustBase):
    def request(self, message=''):
        self.car.instant_book = False
        self.car.save()
        from datetime import timedelta

        from bookings.services import create_booking
        from vrcrides.testing import days_from_now

        start = days_from_now(10)
        booking = create_booking(user=self.renter, vehicle=self.car, start_at=start, end_at=start + timedelta(days=2),
                                 message=message)
        self.hold(booking)
        booking.refresh_from_db()
        return booking

    def get(self, user, booking):
        self.client.force_authenticate(user)
        return self.client.get(reverse('booking-detail', args=[booking.id])).data

    def test_decline_reason_and_released_hold_reach_the_renter_in_their_own_words(self):
        booking = self.request()
        self.assertTrue(self.get(self.owner, booking)['expires_text'].endswith('time'))
        decline_request(booking, actor=self.owner, reason='The car is at the body shop')
        renter = self.get(self.renter, booking)
        owner = self.get(self.owner, booking)
        self.assertIn('The owner did not approve this booking. Reason: The car is at the body shop.',
                      renter['outcome_text'])
        self.assertIn('the hold on your card is released', renter['outcome_text'])
        self.assertTrue(owner['outcome_text'].startswith('You declined this request.'))
        self.assertEqual(renter['money_state'], 'ended')
        self.assertEqual(renter['expires_text'], '')

    def test_paid_cancel_names_the_refund(self):
        booking = self.book()
        self.pay(booking)
        cancel_booking(booking, user=self.renter, reason='Plans changed')
        text = self.get(self.renter, booking)['outcome_text']
        # The person who canceled reads "You canceled" (live QA app walk, Dec 2026); the other side reads who did.
        self.assertTrue(text.startswith('You canceled this booking. Reason: Plans changed.'), text)
        self.assertIn('Refund:', text)
        self.assertTrue(self.get(self.owner, booking)['outcome_text'].startswith(
            'This booking was canceled by the renter.'))

    def test_booking_message_appears_in_messages_for_both_once(self):
        booking = self.request(message='Hi, I would pick up at ten.')
        conv = Conversation.objects.get(booking=booking)
        self.assertEqual(list(conv.messages.values_list('body', flat=True)), ['Hi, I would pick up at ten.'])
        from messaging.services import post_booking_message
        post_booking_message(booking)
        self.assertEqual(Message.objects.filter(conversation=conv).count(), 1)
        self.assertEqual(set(conv.participants.all()), {self.renter, self.owner})

    def test_owner_sees_a_safe_renter_summary_and_the_renter_does_not(self):
        booking = self.request()
        self.licence(self.renter)
        profile = self.get(self.owner, booking)['renter_profile']
        self.assertEqual(profile['license_approved'], True)
        self.assertEqual(profile['past_trips'], 0)
        self.assertNotIn('email', profile)
        self.assertIsNone(self.get(self.renter, booking)['renter_profile'])
