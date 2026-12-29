"""What the renter is told about the charge must be what really happens (2026-12-28 fix round).

Instant-book cars need no owner approval: the card is charged as soon as it is held when the documents are already
fine, or once they are checked. Only cars the owner approves say "only when the owner approves"."""

from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from bookings.services import create_booking
from bookings.tests_card_hold import licence
from users.models import ReviewStatus
from vrcrides.testing import days_from_now, make_user, owner_with_car

CHARGED_NOW = r'^We charge \$[\d,]+(?:\.\d\d)? when you pay\. Your booking is confirmed straight away\.$'
AFTER_LICENSE = (r"^We hold \$[\d,]+(?:\.\d\d)? now and charge it once your driver's license is checked\. "
                 r'No owner approval is needed\.$')
OWNER = r'^We hold \$[\d,]+(?:\.\d\d)? now\. You are charged only when the owner approves'


class ChargeWordsTests(TestCase):
    def setUp(self):
        self.renter = make_user()
        self.client = APIClient()

    def checkout(self, car, user=None):
        if user:
            self.client.force_authenticate(user)
        return self.client.get('/api/checkout/', {
            'vehicle': car.id, 'start_date': days_from_now(5).date().isoformat(),
            'end_date': days_from_now(7).date().isoformat()}).data

    def booking_text(self, car):
        booking = create_booking(user=self.renter, vehicle=car, start_at=days_from_now(5), end_at=days_from_now(7))
        self.client.force_authenticate(self.renter)
        return booking, self.client.get(f'/api/bookings/{booking.id}/').data['hold_text']

    def test_instant_car_with_an_approved_license_is_charged_straight_away(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=True)
        licence(self.renter, ReviewStatus.APPROVED)
        self.assertRegex(self.checkout(car, self.renter)['hold_text'], CHARGED_NOW)
        self.assertRegex(self.booking_text(car)[1], CHARGED_NOW)

    def test_instant_car_waiting_for_the_license_says_so_and_never_mentions_approval_by_the_owner(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=True)
        self.assertRegex(self.checkout(car)['hold_text'], AFTER_LICENSE)  # a guest: license still to check
        licence(self.renter)
        self.assertRegex(self.booking_text(car)[1], AFTER_LICENSE)

    def test_cars_the_owner_approves_keep_the_approval_wording(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=False)
        licence(self.renter, ReviewStatus.APPROVED)
        self.assertRegex(self.checkout(car, self.renter)['hold_text'], OWNER + r'\.$')
        self.assertRegex(self.booking_text(car)[1], OWNER + r'\.$')

    def test_approval_text_for_instant_cars_says_no_owner_approval(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=True)
        self.assertIn('no owner approval', self.checkout(car)['approval_text'].lower())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_the_card_step_email_says_the_same_as_the_page(self):
        _, _, car = owner_with_car(drive_mode='self_drive', instant=True)
        licence(self.renter, ReviewStatus.APPROVED)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            booking, text = self.booking_text(car)
        body = '\n'.join(m.body for m in mail.outbox if m.subject.startswith('Add your card'))
        self.assertIn(text, body)
        self.assertNotIn('approved', body.split('VRC Rides')[0].lower())
