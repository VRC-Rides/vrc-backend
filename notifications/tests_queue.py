"""The email queue never loses a real email: the daily limit or a temporary error keeps it queued; it goes out
once when sending is possible again, urgent first, and only if it is still true."""

import smtplib
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from adminops.alerts import alert_queryset, alert_row, open_count
from notifications import queue
from notifications.models import NotificationTask
from notifications.services import notify


class LimitError(Exception):
    """What boto3 raises at the SES daily limit."""

    response = {'Error': {'Code': 'TooManyRequestsException', 'Message': 'Daily message quota exceeded.'}}


def _limit(*args, **kwargs):
    raise LimitError('An error occurred (TooManyRequestsException): Daily message quota exceeded.')


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class QueueTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(email='renter@example.com', password='x' * 12, first_name='Rae')
        self.admin = User.objects.create_user(email='admin@example.com', password='x' * 12, role='admin')

    def queue_one(self, event='welcome', ctx=None):
        with self.captureOnCommitCallbacks(execute=False):
            task = notify(user=self.user, event=event, context=ctx or {})
        return task

    def test_the_daily_limit_keeps_every_email_queued_and_each_goes_out_once_later(self):
        tasks = [self.queue_one(), self.queue_one('new_message', {'sender_name': 'Sam', 'preview': 'Hi'})]
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=_limit):
            for _ in range(6):  # far more tries than the old limit of four
                for t in tasks:
                    queue.send_task(t.id)
                queue.resume()
        for t in tasks:
            t.refresh_from_db()
            self.assertEqual(t.status, 'queued')
            self.assertIn('daily sending limit', t.last_error)
        queue.resume()
        NotificationTask.objects.update(next_attempt_at=None)
        mail.outbox.clear()
        queue.send_waiting()
        self.assertEqual(queue.send_waiting()['sent'], 0)  # never a second copy
        to_renter = [m for m in mail.outbox if m.to == ['renter@example.com']]
        self.assertEqual(len(to_renter), 2)
        self.assertEqual(set(NotificationTask.objects.filter(channel='email', user=self.user)
                             .values_list('status', flat=True)), {'sent'})

    def test_only_a_refused_address_is_a_permanent_failure(self):
        task = self.queue_one()
        refused = smtplib.SMTPRecipientsRefused({'renter@example.com': (550, b'no such user')})
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=refused):
            self.assertEqual(queue.send_task(task.id), 'failed')
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        alert = alert_queryset().get(action='alert: An email address was refused')
        self.assertNotIn('550', alert.metadata['body'])
        self.assertNotIn('@', alert.metadata['body'])

    def test_a_temporary_error_waits_and_is_retried(self):
        task = self.queue_one()
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=ConnectionError('reset')):
            self.assertEqual(queue.send_task(task.id), 'waiting')
        task.refresh_from_db()
        self.assertEqual((task.status, task.attempts), ('queued', 1))
        self.assertGreater(task.next_attempt_at, timezone.now())

    def test_one_plain_alert_for_the_limit_not_one_per_email_and_it_closes_itself(self):
        tasks = [self.queue_one() for _ in range(3)]
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=_limit):
            for t in tasks:
                queue.send_task(t.id)
                queue.resume()
        alerts = alert_queryset().filter(action__startswith='alert: Emails are waiting')
        self.assertEqual(alerts.count(), 1)
        body = alerts.get().metadata['body']
        self.assertNotIn('TooManyRequests', body)
        self.assertNotIn('quota exceeded', body.lower())
        self.assertFalse(alert_queryset().filter(action='alert: An email could not be sent').exists())
        NotificationTask.objects.update(next_attempt_at=None)
        queue.send_waiting()
        open_count()
        self.assertTrue(alert_row(alerts.select_related('state').get())['done'])

    def test_urgent_emails_go_first_when_sending_resumes(self):
        normal = self.queue_one()
        with self.captureOnCommitCallbacks(execute=False):
            from notifications.services import queue_email

            urgent = queue_email(self.user, 'verify_email', self.user.email)
        self.user.email_verified_at = None
        self.user.save(update_fields=['email_verified_at'])
        order = []
        real_send = queue._send

        def spy(task):
            order.append(task.payload['event'])
            return real_send(task)

        with mock.patch('notifications.queue._send', side_effect=spy):
            queue.send_waiting()
        self.assertEqual(order, ['verify_email', 'welcome'])
        self.assertEqual(urgent.priority, 0)
        self.assertEqual(normal.priority, 1)

    def test_a_delayed_password_reset_link_still_works_when_it_arrives(self):
        from django.contrib.auth.tokens import default_token_generator

        from accounts.tasks import send_password_reset_for

        with mock.patch('notifications.tasks.deliver_notification.delay'):
            self.assertTrue(send_password_reset_for('renter@example.com'))
        task = NotificationTask.objects.get(payload__event='password_reset')
        self.assertNotIn('token', str(task.payload))  # the link is never stored
        task.created_at = timezone.now() - timedelta(hours=5)  # far longer than the link is valid
        task.save(update_fields=['created_at'])
        mail.outbox.clear()
        queue.send_waiting()
        self.assertEqual(len(mail.outbox), 1)
        import re

        token = re.search(r'token=([\w-]+)', mail.outbox[0].body).group(1)
        self.assertTrue(default_token_generator.check_token(self.user, token))

    def test_only_the_newest_reset_is_sent(self):
        from accounts.tasks import send_password_reset_for

        with mock.patch('notifications.tasks.deliver_notification.delay'):
            send_password_reset_for('renter@example.com')
            send_password_reset_for('renter@example.com')
        mail.outbox.clear()
        queue.send_waiting()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sorted(NotificationTask.objects.filter(payload__event='password_reset')
                                .values_list('status', flat=True)), ['sent', 'skipped'])


class StillTrueTests(TestCase):
    """A delayed email is checked again before it goes out."""

    def setUp(self):
        cache.clear()
        from decimal import Decimal

        from bookings.models import Booking
        from vrcrides.testing import days_from_now, make_user, owner_with_car

        self.owner, _, self.car = owner_with_car()
        self.renter = make_user('rae@test.com', first_name='Rae')
        start = days_from_now(3)
        self.booking = Booking.objects.create(user=self.renter, vehicle=self.car, start_at=start,
                                              end_at=start + timedelta(days=2), status='awaiting_payment',
                                              total_amount=Decimal('400.00'), currency='USD')

    def queued(self, event):
        with self.captureOnCommitCallbacks(execute=False):
            return notify(user=self.renter, event=event, context={'booking_id': self.booking.id})

    def test_pay_now_is_not_sent_once_the_booking_no_longer_waits_for_payment(self):
        task = self.queued('booking_created')
        self.booking.status = 'expired'
        self.booking.save(update_fields=['status'])
        self.assertEqual(queue.send_task(task.id), 'skipped')
        task.refresh_from_db()
        self.assertEqual(task.status, 'skipped')
        self.assertIn('expired', task.last_error)

    def test_trip_starts_soon_is_not_sent_after_pickup(self):
        task = self.queued('trip_reminder')
        self.booking.status = 'confirmed'
        self.booking.start_at = timezone.now() - timedelta(hours=1)
        self.booking.save(update_fields=['status', 'start_at'])
        self.assertEqual(queue.send_task(task.id), 'skipped')

    def test_after_a_cancellation_only_the_emails_that_are_still_true_go_out(self):
        tasks = {e: self.queued(e) for e in ('payment_succeeded', 'deposit_held', 'booking_cancelled',
                                             'deposit_released')}
        self.booking.status = 'cancelled'
        self.booking.save(update_fields=['status'])
        results = {e: queue.send_task(t.id) for e, t in tasks.items()}
        self.assertEqual(results, {'payment_succeeded': 'skipped', 'deposit_held': 'skipped',
                                   'booking_cancelled': 'sent', 'deposit_released': 'sent'})

    def test_still_true_email_is_sent(self):
        self.assertEqual(queue.send_task(self.queued('booking_created').id), 'sent')


class SampleRoomTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_samples_wait_while_a_real_email_waits_and_leave_room_in_the_limit(self):
        user = User.objects.create_user(email='r@example.com', password='x' * 12)
        with mock.patch('notifications.queue.ses_quota', return_value=(200.0, 150.0)):
            self.assertEqual(queue.room_for_samples(), 0)  # 200 - 150 - reserve 50
        with mock.patch('notifications.queue.ses_quota', return_value=(200.0, 100.0)):
            self.assertEqual(queue.room_for_samples(), 50)
            with self.captureOnCommitCallbacks(execute=False):
                notify(user=user, event='welcome', context={})
            self.assertEqual(queue.room_for_samples(), 0)  # a real email waits: it goes first

    def test_simulated_limit_holds_everything_until_lifted(self):
        user = User.objects.create_user(email='r@example.com', password='x' * 12)
        with self.captureOnCommitCallbacks(execute=False):
            task = notify(user=user, event='welcome', context={})
        with override_settings(ENVIRONMENT='staging'):
            queue.simulate_limit(True)
            self.assertEqual(queue.send_task(task.id), 'waiting')
            queue.simulate_limit(False)
            NotificationTask.objects.update(next_attempt_at=None)
            self.assertEqual(queue.send_waiting()['sent'], 1)


class ReviewFixQueueTests(StillTrueTests):
    def test_under_review_reaches_a_booking_still_waiting_for_payment(self):
        self.assertEqual(queue.send_task(self.queued('booking_under_review').id), 'sent')

    def test_a_setup_error_waits_instead_of_failing_for_good(self):
        class SetupError(Exception):
            response = {'Error': {'Code': 'NotFoundException', 'Message': 'Configuration set does not exist'}}

        task = self.queued('booking_created')
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=SetupError('missing set')):
            self.assertEqual(queue.send_task(task.id), 'waiting')
        self.assertFalse(alert_queryset().filter(action='alert: An email address was refused').exists())

    def test_a_reset_is_not_sent_to_an_address_the_account_no_longer_has(self):
        from notifications.services import queue_email

        with self.captureOnCommitCallbacks(execute=False):
            task = queue_email(self.renter, 'password_reset', 'old@test.com')
        self.assertEqual(queue.send_task(task.id), 'skipped')
        self.renter.is_active = False
        self.renter.save(update_fields=['is_active'])
        with self.captureOnCommitCallbacks(execute=False):
            task = queue_email(self.renter, 'password_reset', self.renter.email)
        self.assertEqual(queue.send_task(task.id), 'skipped')


class OwnQuotaTests(TestCase):
    @override_settings(EMAIL_BACKEND='notifications.mail.RoutingEmailBackend', SES_DAILY_LIMIT=200)
    def test_without_permission_to_read_ses_the_quota_comes_from_our_own_sends(self):
        from notifications.models import EmailDelivery

        for i in range(30):
            EmailDelivery.objects.create(recipient='a@example.com', subject=f's{i}')
        EmailDelivery.objects.create(recipient='a@example.com', subject='x', status='failed')
        with mock.patch('notifications.mail._ses_client', side_effect=RuntimeError('AccessDenied')):
            self.assertEqual(queue.ses_quota(), (200.0, 30.0))
