"""The full set of emails: every one renders, the template is safe on phones and in dark mode, the QA sample command
refuses what it must, and the exact pickup address only reaches people who may have it."""

import re
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock

from decimal import Decimal

from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APITestCase

from bookings.models import Booking
from bookings.services import create_booking
from notifications.catalog import ACCOUNT_EVENTS, CATALOG, LEGACY_EVENTS, TEMPLATE_ONLY
from notifications.compose import compose
from notifications.emails import BUILDERS, SIMPLE
from notifications.models import NotificationTask
from notifications.samples import build_samples
from notifications.services import notify
from notifications.tasks import deliver_notification
from payments.tests_launch import MoneyBase
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car

ADDRESS_LINE = '77 Secret Lane'


@override_settings(FRONTEND_BASE_URL='https://vrcrides.example')
class EverySampleRendersTests(TestCase):
    def setUp(self):
        self.samples = build_samples()

    def test_every_event_in_the_code_is_in_the_catalog(self):
        in_catalog = {event for _a, event, *_ in CATALOG}
        in_code = set(BUILDERS) | set(SIMPLE)
        self.assertEqual(in_code - in_catalog - set(LEGACY_EVENTS), set())
        self.assertEqual(in_catalog - in_code - set(ACCOUNT_EVENTS), set())

    def test_subjects_are_numbered_and_every_part_renders(self):
        total = len(CATALOG)
        self.assertGreaterEqual(total, 60)
        for sample in self.samples:
            self.assertTrue(sample['subject'].startswith(f"[QA2 {sample['number']:02d}/{total}] "), sample['subject'])
            for part in ('text', 'html'):
                self.assertTrue(sample[part].strip(), sample['event'])
                self.assertNotRegex(sample[part], r'\{\{|\}\}|\{[a-z_]+\}|\bNone\b|America/|Europe/', sample['event'])
            self.assertNotIn('staging', sample['html'].lower(), sample['event'])
            self.assertNotRegex(sample['subject'] + sample['text'], r'[\U0001F300-\U0001FAFF\u2600-\u27BF]')

    def test_template_has_dark_mode_phone_layout_and_no_text_in_images(self):
        html = self.samples[0]['html']
        self.assertIn('<meta name="color-scheme" content="light dark">', html)
        self.assertIn('<meta name="supported-color-schemes" content="light dark">', html)
        self.assertIn('prefers-color-scheme: dark', html)
        self.assertIn('width=device-width', html)
        self.assertIn('max-width:600px', html)
        # The only image of an account email is the badge, beside the name as text.
        self.assertEqual(re.findall(r'<img[^>]+src="([^"]+)"', html), ['https://vrcrides.example/images/brand/email-badge.png'])
        self.assertIn('>VRC Rides</td>', html)

    def test_car_photo_has_alt_text_and_the_car_name_is_text(self):
        from notifications.catalog import sample_context

        subject, text, html = compose('payment_succeeded', sample_context(
            {'amount': '612.40', 'vehicle_image': 'https://img.example/car_email_large.jpg'}), enrich_facts=False)
        # The photo fills the box (600 wide, 1px border).
        self.assertIn('<img src="https://img.example/car_email_large.jpg" alt="1977 Chevrolet Corvette" width="598" height="399"', html)
        self.assertIn('Mar 12, 2027, 10:00 AM', html)
        self.assertIn('Mar 12, 2027, 10:00 AM', text)

    def test_facts_block_has_the_address_only_where_the_catalog_allows(self):
        for sample in self.samples:
            has = '1200 Example Street' in sample['html']
            self.assertEqual(has, '1200 Example Street' in sample['text'], sample['event'])
            if has:
                self.assertIn(sample['event'], ('payment_succeeded', 'trip_reminder', 'owner_trip_reminder',
                                                'owner_booking_confirmed', 'check_in_done'))
        for event in ('booking_created', 'booking_held', 'booking_cancelled', 'owner_booking_cancelled', 'refund_issued'):
            sample = next(s for s in self.samples if s['event'] == event)
            self.assertNotIn('Example Street', sample['html'] + sample['text'])

    def test_template_only_emails_are_marked(self):
        self.assertEqual([e for _a, e, st, *_ in CATALOG if st == TEMPLATE_ONLY], ['account_deletion_requested'])


@override_settings(ENVIRONMENT='staging', QA_EMAIL_ALLOW=['qa@example.com'], FRONTEND_BASE_URL='https://vrcrides.example',
                   DEFAULT_FROM_EMAIL='VRC Rides <no-reply@vrcrides.example>')
class SampleCommandTests(TestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command('send_email_samples', *args, stdout=out)
        return out.getvalue()

    @override_settings(QA_EMAIL_ALLOW=['first@example.com', 'second@example.org'])
    def test_to_allowed_number_sends_there_slowly_and_never_prints_the_address(self):
        from django.core import mail

        with mock.patch('time.sleep') as slept:
            out = self.run_command('--to-allowed', '2', '--only', '1', '--pause', '2', '--no-check')
        self.assertEqual([m.to for m in mail.outbox], [['second@example.org']])
        self.assertNotIn('second@example.org', out)
        self.assertIn('address #2 (example.org)', out)
        slept.assert_not_called()  # one email: no pause before the first

    def test_samples_come_from_a_real_test_booking_and_greet_sam(self):
        from assets.models import VehicleImage
        owner, _org, car = owner_with_car()
        owner.email = 'owner-sample@example.com'
        owner.save(update_fields=['email'])
        car.name = '1957 Chevrolet Bel Air'
        car.save(update_fields=['name'])
        VehicleImage.objects.create(vehicle=car, image='vehicles/1/a.jpg')
        renter = make_user('renter-sample@example.com', first_name='Robin')
        booking = create_booking(user=renter, vehicle=car, start_at=days_from_now(4), end_at=days_from_now(6))
        samples = build_samples()
        confirmed = next(s for s in samples if s['event'] == 'payment_succeeded')
        self.assertIn('1957 Chevrolet Bel Air', confirmed['subject'])
        self.assertIn(f'/dashboard/bookings/{booking.id}', confirmed['html'])
        self.assertIn('Hi Sam,', confirmed['text'])
        self.assertNotIn('Hi Robin', ' '.join(s['text'] for s in samples))

    def test_sample_amounts_agree_with_the_booking_they_show(self):
        import re

        from assets.models import VehicleImage

        owner, _org, car = owner_with_car(daily_rate='285.00')
        owner.email = 'owner-amounts@example.com'
        owner.save(update_fields=['email'])
        VehicleImage.objects.create(vehicle=car, image='vehicles/1/a.jpg')
        renter = make_user('renter-amounts@example.com')
        booking = create_booking(user=renter, vehicle=car, start_at=days_from_now(4), end_at=days_from_now(6))
        total = f'${booking.total_amount:,.2f}'.replace('.00', '')
        by_number = {s['event'] + ':' + s['audience']: s['text'] for s in build_samples()}
        for key in ('booking_created:Renter', 'booking_cancelled:Renter', 'refund_issued:Renter'):
            amounts = set(re.findall(r'\$[0-9,]+(?:\.[0-9]{2})?', by_number[key]))
            amounts -= {a for a in amounts if a not in (total,) and key == 'booking_cancelled:Renter'
                        and a in by_number[key].split('free on the same dates')[-1]}
            self.assertEqual(amounts, {total}, f'{key}: {amounts} vs booking total {total}')
        owner_amounts = set(re.findall(r'\$[0-9,.]+[0-9]', by_number['owner_booking_confirmed:Owner']))
        self.assertEqual(len(owner_amounts), 1)
        self.assertLess(float(owner_amounts.pop()[1:].replace(',', '')), float(booking.total_amount))

    def test_samples_use_one_bookings_numbers_and_real_deadlines(self):
        # Finish round: the payout sample said $575.66, which did not match its booking; some deadlines read
        # "the time shown on the booking page" instead of a date.
        import re

        from assets.models import VehicleImage
        from payments.money import booking_split

        owner, _org, car = owner_with_car(daily_rate='285.00', deposit='400')
        owner.email = 'owner-match@example.com'
        owner.save(update_fields=['email'])
        VehicleImage.objects.create(vehicle=car, image='vehicles/1/a.jpg')
        renter = make_user('renter-match@example.com')
        booking = create_booking(user=renter, vehicle=car, start_at=days_from_now(4), end_at=days_from_now(6))
        share = booking_split(booking)['owner_share']
        payout = f'${share:,.2f}'.replace('.00', '')
        samples = {s['event'] + ':' + s['audience']: s['text'] for s in build_samples()}
        everything = ' '.join(samples.values())
        self.assertNotIn('575.66', everything)
        self.assertNotIn('the time shown on the booking page', everything)
        for key in ('payout_sent:Owner', 'owner_booking_confirmed:Owner'):
            self.assertIn(payout, samples[key], key)
        claim = samples['damage_claim_decided_renter:Renter']
        self.assertEqual(set(re.findall(r'\$[0-9,]+(?:\.[0-9]{2})?', claim)), {'$400'})
        # Email approval round: the whole deposit is taken, so nothing of it is "released".
        self.assertNotIn('rest is released', claim)
        self.assertIn('the whole deposit', claim)

    def test_sends_numbered_samples_to_an_allowed_address(self):
        self.run_command('--to', 'QA@example.com', '--only', '3', '--no-check')
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(mail.outbox[0].subject.startswith(f'[QA2 03/{len(CATALOG)}] '))
        self.assertEqual(mail.outbox[0].to, ['qa@example.com'])
        self.assertEqual(mail.outbox[0].alternatives[0][1], 'text/html')

    def test_sends_all(self):
        self.run_command('--to', 'qa@example.com', '--no-check')
        self.assertEqual(len(mail.outbox), len(CATALOG))

    def test_a_photo_or_link_that_does_not_open_stops_everything(self):
        with mock.patch('notifications.management.commands.send_email_samples._opens', return_value='HTTP 404'):
            with self.assertRaises(CommandError):
                self.run_command('--to', 'qa@example.com')
        self.assertEqual(mail.outbox, [])
        with mock.patch('notifications.management.commands.send_email_samples._opens', return_value=''):
            self.run_command('--to', 'qa@example.com', '--only', '1')
        self.assertEqual(len(mail.outbox), 1)

    def test_mailbox_option_sends_to_the_test_mailbox_address(self):
        self.run_command('--mailbox', '--only', '2', '--no-check')
        self.assertEqual(mail.outbox[0].to, ['samples@example.com'])

    def test_refuses_an_address_that_is_not_allowed(self):
        with self.assertRaises(CommandError):
            self.run_command('--to', 'someone@example.net')
        self.assertEqual(mail.outbox, [])

    @override_settings(ENVIRONMENT='production')
    def test_refuses_in_production(self):
        with self.assertRaises(CommandError):
            self.run_command('--to', 'qa@example.com')
        self.assertEqual(mail.outbox, [])

    def test_dry_run_sends_nothing_and_out_writes_html(self):
        with tempfile.TemporaryDirectory() as folder:
            self.run_command('--to', 'qa@example.com', '--dry-run', '--out', folder, '--no-check')
            files = list(Path(folder).glob('*.html'))
            self.assertEqual(len(files), len(CATALOG))
        self.assertEqual(mail.outbox, [])


@override_settings(FRONTEND_BASE_URL='https://vrcrides.example', ENVIRONMENT='development')
class AddressPrivacyTests(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.renter = make_user('renter-privacy@test.com', first_name='Sam')
        self.owner, self.org, self.vehicle = owner_with_car(daily_rate='150.00', address_line=ADDRESS_LINE,
                                                            pickup_instructions='Ring the bell twice.')
        start = days_from_now(3)
        self.booking = create_booking(user=self.renter, vehicle=self.vehicle, start_at=start,
                                      end_at=start + timedelta(days=2))

    def send(self, user, event, **ctx):
        mail.outbox.clear()
        task = notify(user=user, event=event, context={'booking_id': self.booking.id, **ctx})
        deliver_notification(task.id)
        if not mail.outbox:  # no longer true for this booking, so not sent at all (notifications/queue.py)
            task.refresh_from_db()
            self.assertEqual(task.status, 'skipped', event)
            return ''
        msg = mail.outbox[0]
        return msg.body + msg.alternatives[0][0]

    def set_status(self, status):
        Booking.objects.filter(pk=self.booking.pk).update(status=status)

    def test_renter_and_owner_get_the_address_when_confirmed(self):
        self.set_status(Booking.Status.CONFIRMED)
        for user, event in ((self.renter, 'payment_succeeded'), (self.renter, 'trip_reminder'),
                            (self.owner, 'owner_trip_reminder')):
            text = self.send(user, event)
            self.assertIn(ADDRESS_LINE, text, event)
            self.assertIn('Ring the bell twice.', text, event)
            self.assertIn('Mountain time', text)

    def test_no_address_before_confirmation(self):
        for status in (Booking.Status.REQUESTED, Booking.Status.AWAITING_PAYMENT, Booking.Status.HELD):
            self.set_status(status)
            for event in ('booking_created', 'booking_held', 'payment_succeeded', 'trip_reminder'):
                self.assertNotIn(ADDRESS_LINE, self.send(self.renter, event), (status, event))

    def test_no_address_after_cancel_even_if_the_email_was_queued_earlier(self):
        self.set_status(Booking.Status.CONFIRMED)
        mail.outbox.clear()
        task = notify(user=self.renter, event='payment_succeeded', context={'booking_id': self.booking.id})
        self.set_status(Booking.Status.CANCELLED)
        deliver_notification(task.id)
        # "You are booked" is no longer true once canceled: it is not sent, so it cannot carry the address.
        self.assertEqual(mail.outbox, [])
        task.refresh_from_db()
        self.assertEqual(task.status, 'skipped')
        for event in ('booking_cancelled', 'owner_booking_cancelled'):
            self.assertNotIn(ADDRESS_LINE, self.send(self.owner, event))

    def test_someone_else_never_gets_booking_facts(self):
        self.set_status(Booking.Status.CONFIRMED)
        stranger = make_user('stranger-privacy@test.com')
        text = self.send(stranger, 'trip_reminder')
        self.assertNotIn(ADDRESS_LINE, text)
        self.assertNotIn('Mountain time', text)

    def test_trip_total_only_where_it_was_or_will_be_charged(self):
        from notifications.facts import enrich
        for event in ('booking_created', 'booking_held', 'booking_accepted', 'payment_succeeded', 'trip_reminder'):
            self.assertIn('facts_total', enrich(self.renter, event, {'booking_id': self.booking.id}), event)
        for event in ('booking_cancelled', 'booking_declined', 'booking_expired', 'booking_hold_expired',
                      'refund_issued', 'payment_failed', 'new_message', 'deposit_released'):
            self.assertNotIn('facts_total', enrich(self.renter, event, {'booking_id': self.booking.id}), event)
        for sample in build_samples():
            if sample['event'] in ('booking_cancelled', 'refund_issued', 'booking_declined'):
                self.assertNotIn('>Total<', sample['html'], sample['event'])

    def test_address_is_not_stored_in_the_notification_row(self):
        self.set_status(Booking.Status.CONFIRMED)
        self.send(self.renter, 'payment_succeeded')
        self.assertNotIn(ADDRESS_LINE, str(NotificationTask.objects.latest('id').payload))


class NewTriggersTests(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.renter = make_user('renter-trig@test.com', first_name='Sam')
        self.owner, self.org, self.vehicle = owner_with_car(daily_rate='150.00')

    def events(self):
        return list(NotificationTask.objects.values_list('payload__event', 'user__email'))

    def test_welcome_is_sent_once_when_the_address_is_confirmed(self):
        from accounts.emails import verification_token

        type(self.renter).objects.filter(pk=self.renter.pk).update(email_verified_at=None)
        for _ in range(2):
            self.client.post('/api/auth/email/verify/', {'token': verification_token(self.renter)}, format='json')
        self.assertEqual(self.events().count(('welcome', 'renter-trig@test.com')), 1)

    def test_check_in_and_return_tell_the_other_side(self):
        from trips.models import TripCheck
        from trips.services import record_check

        start = days_from_now(0, 2)
        booking = create_booking(user=self.renter, vehicle=self.vehicle, start_at=start, end_at=start + timedelta(days=2))
        Booking.objects.filter(pk=booking.pk).update(status=Booking.Status.CONFIRMED)
        booking.refresh_from_db()
        from trips.tests import png

        def three():
            return dict(photos=[png('a.png'), png('b.png'), png('c.png')], photo_kinds=['car', 'car', 'odometer'])

        record_check(booking=booking, user=self.renter, kind=TripCheck.Kind.CHECK_IN, odometer=1000, fuel_level=50,
                     **three())
        record_check(booking=booking, user=self.owner, kind=TripCheck.Kind.CHECK_IN, confirm=True)
        booking.refresh_from_db()
        record_check(booking=booking, user=self.owner, kind=TripCheck.Kind.CHECK_OUT, odometer=1200, fuel_level=40,
                     early_return_ok=True, **three())
        events = self.events()
        self.assertIn(('check_in_done', self.owner.email), events)
        self.assertIn(('return_done', self.renter.email), events)

    def test_account_deleted_email_goes_to_the_old_address(self):
        from unittest.mock import patch

        from accounts.emails import send_account_deleted

        with patch('accounts.emails.transaction.on_commit', side_effect=lambda fn, *a, **k: fn()):
            send_account_deleted('former@example.com', 'Sam')
        self.assertEqual(mail.outbox[-1].to, ['former@example.com'])
        self.assertEqual(mail.outbox[-1].subject, 'Your VRC Rides account was deleted')

    def test_compose_matches_what_is_sent(self):
        subject, text, html = compose('welcome', {'first_name': 'Sam'})
        self.assertEqual(subject, 'Welcome to VRC Rides')
        self.assertIn('Browse cars', html)


class DepositEmailTests(MoneyBase):
    def test_deposit_held_then_released_go_to_the_renter(self):
        from payments.models import Deposit
        from payments.services import authorize_deposit, release_deposit

        self.car.security_deposit = Decimal('300')
        self.car.save()
        booking = self.book(start_days=1, nights=3)
        self.renter.stripe_customer_id = 'cus_x'
        self.renter.save()
        self.pay(booking)
        deposit = Deposit.objects.get(booking=booking)
        authorize_deposit(deposit)
        authorize_deposit(deposit)  # a renewal is not a second "held" email
        release_deposit(Deposit.objects.get(pk=deposit.pk))
        mine = list(NotificationTask.objects.filter(user=self.renter).values_list('payload__event', flat=True))
        self.assertEqual(mine.count('deposit_held'), 1)
        self.assertEqual(mine.count('deposit_released'), 1)


class CatalogDocTests(SimpleTestCase):
    def test_docs_list_every_event(self):
        text = (Path(__file__).resolve().parent.parent / 'docs' / 'emails.md').read_text(encoding='utf-8')
        for _audience, event, *_ in CATALOG:
            self.assertIn(f'`{event}`', text)
