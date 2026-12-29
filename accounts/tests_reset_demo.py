import io

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from accounts.models import User
from assets.models import Vehicle
from bookings.models import Booking
from marketplace.models import Offer
from messaging.models import Conversation, Message


@override_settings(DEBUG=True, ENVIRONMENT='development')
class ResetDemoDataTests(TestCase):
    def test_refuses_when_any_account_is_not_a_test_account(self):
        User.objects.create_user(email='someone@gmail.com', password='x-Long-pass-1')
        with self.assertRaisesMessage(CommandError, 'not demo or test accounts'):
            call_command('reset_demo_data', '--yes', stdout=io.StringIO())
        self.assertTrue(User.objects.filter(email='someone@gmail.com').exists())

    @override_settings(DEBUG=False, ENVIRONMENT='staging')
    def test_refuses_without_debug(self):
        with self.assertRaisesMessage(CommandError, 'DEBUG on'):
            call_command('reset_demo_data', '--yes')

    def test_needs_yes(self):
        with self.assertRaisesMessage(CommandError, '--yes'):
            call_command('reset_demo_data')

    def test_reset_removes_test_accounts_and_leaves_clean_stories(self):
        out = io.StringIO()
        call_command('seed_demo_data', stdout=out)
        junk = User.objects.create_user(email='e2e-busy-1@example.com', password='x-Long-pass-1')
        draft = Vehicle.objects.create(organization=Vehicle.objects.first().organization, year=1964, make='Ford',
                                       model='Falcon', registration_number='TEST-1', daily_rate=1)

        call_command('reset_demo_data', '--yes', stdout=out)

        self.assertFalse(User.objects.filter(pk=junk.pk).exists())
        self.assertFalse(Vehicle.objects.filter(pk=draft.pk).exists())
        self.assertFalse(Vehicle.objects.exclude(registration_number__startswith='DEMO-').exists())
        statuses = sorted(Booking.objects.values_list('status', flat=True))
        self.assertEqual(statuses, ['cancelled', 'completed', 'confirmed', 'requested'])
        self.assertEqual(Offer.objects.filter(made_by='seller').count(), 1)
        self.assertEqual(Conversation.objects.count(), 2)
        # The saved-search email samples need one real saved search of a test account.
        from marketplace.models import SavedSearch
        saved = SavedSearch.objects.get()
        self.assertEqual((saved.user.email, saved.kind, saved.alerts_enabled), ('renter@example.com', 'rent', True))
        bodies = list(Message.objects.values_list('body', flat=True))
        self.assertEqual(len(bodies), len(set(bodies)), 'no duplicate messages')

        # Running it again gives the same clean set, not twice as much.
        call_command('reset_demo_data', '--yes', stdout=out)
        self.assertEqual(Booking.objects.count(), 4)
        self.assertEqual(Message.objects.count(), 4)
