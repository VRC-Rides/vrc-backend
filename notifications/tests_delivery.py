"""Real email is tracked until SES says it was delivered; failures are retried and alert the admins."""

from io import StringIO
from unittest import mock

from django.core.mail import EmailMessage
from django.core.management import call_command
from django.test import TestCase, override_settings

from accounts.models import User
from notifications.mail import RoutingEmailBackend
from notifications.models import EmailDelivery, NotificationTask
from notifications.ses_events import handle_event

ALLOWED = ['srini@example.com']


def backend(message_id='ses-1', error=None):
    b = RoutingEmailBackend()
    b._ses = mock.Mock()
    if error:
        b._ses.send_email.side_effect = error
    else:
        b._ses.send_email.return_value = {'MessageId': message_id}
    b._mailbox = mock.Mock()
    return b


def event(kind, message_id='ses-1', **extra):
    return {'eventType': kind, 'mail': {'messageId': message_id}, **extra}


@override_settings(ENVIRONMENT='staging', QA_EMAIL_ALLOW=ALLOWED)
class DeliveryTests(TestCase):
    def send(self, subject='[QA3 01/02] Hello', **kw):
        backend(**kw).send_messages([EmailMessage(subject, 'Body', 'no-reply@vrcrides.com', ALLOWED)])

    def test_send_is_recorded_as_handed_over_not_delivered(self):
        self.send()
        row = EmailDelivery.objects.get()
        self.assertEqual((row.message_id, row.status), ('ses-1', 'sent'))
        handle_event(event('Delivery', delivery={'smtpResponse': '250 OK'}))
        row.refresh_from_db()
        self.assertEqual(row.status, 'delivered')

    def test_a_late_delay_event_never_undoes_delivered(self):
        self.send()
        handle_event(event('Delivery'))
        handle_event(event('DeliveryDelay'))
        self.assertEqual(EmailDelivery.objects.get().status, 'delivered')

    def test_bounce_alerts_admins_but_an_admin_alert_bounce_does_not_loop(self):
        User.objects.create_user(email='admin@example.com', password='x' * 12, role='admin')
        self.send()
        with mock.patch('notifications.services.alert_admins') as alert:
            handle_event(event('Bounce', bounce={'bounceType': 'Transient', 'bouncedRecipients': []}))
            self.assertEqual(alert.call_count, 1)
            self.send(subject='[Admin] Something', message_id='ses-2')
            handle_event(event('Bounce', 'ses-2', bounce={'bounceType': 'Transient', 'bouncedRecipients': []}))
            self.assertEqual(alert.call_count, 1)
        self.assertEqual(EmailDelivery.objects.get(message_id='ses-1').status, 'bounced')

    def test_a_send_error_is_recorded_and_raised(self):
        with self.assertRaises(RuntimeError):
            self.send(error=RuntimeError('Throttling'))
        row = EmailDelivery.objects.get()
        self.assertEqual(row.status, 'failed')
        self.assertIn('Throttling', row.detail)

    def test_report_counts_delivered_only(self):
        self.send(subject='[QA3 01/02] A', message_id='a')
        self.send(subject='[QA3 02/02] B', message_id='b')
        handle_event(event('Delivery', 'a'))
        out = StringIO()
        call_command('email_delivery_report', subject='[QA3', stdout=out)
        self.assertIn('Delivered: 1 of 2', out.getvalue())
        self.assertIn('sent: [QA3 02/02] B', out.getvalue())
        self.assertNotIn('srini@', out.getvalue())


class RetryAlertTests(TestCase):
    """A temporary error never turns into a lost email or one alert per email; a refused address alerts once."""

    def test_a_temporary_error_keeps_the_email_queued_without_an_alert(self):
        from notifications.tasks import deliver_notification

        user = User.objects.create_user(email='r@example.com', password='x' * 12)
        task = NotificationTask.objects.create(user=user, channel='email', payload={
            'event': 'welcome', 'to': 'r@example.com', 'context': {'first_name': 'R'}})
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=RuntimeError('down')), \
                mock.patch('notifications.services.alert_admins') as alert:
            for _ in range(5):
                deliver_notification(task.id)
                NotificationTask.objects.filter(pk=task.pk).update(next_attempt_at=None)
        task.refresh_from_db()
        self.assertEqual(task.status, 'queued')
        alert.assert_not_called()

    def test_a_refused_admin_alert_never_alerts_again(self):
        import smtplib

        from notifications.tasks import deliver_notification

        admin = User.objects.create_user(email='a@example.com', password='x' * 12, role='admin')
        task = NotificationTask.objects.create(user=admin, channel='email', payload={
            'event': 'admin_alert', 'to': 'a@example.com', 'context': {'subject': 'X', 'body': 'Y'}})
        refused = smtplib.SMTPRecipientsRefused({'a@example.com': (550, b'no')})
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=refused), \
                mock.patch('notifications.services.alert_admins') as alert:
            deliver_notification(task.id)
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        alert.assert_not_called()


@override_settings(ENVIRONMENT='staging', QA_EMAIL_ALLOW=ALLOWED)
class AlertListBounceTests(TestCase):
    def test_a_bounced_alert_list_email_does_not_alert_again(self):
        backend(message_id='ses-9').send_messages([EmailMessage(
            '[VRC Rides alert] Deposit hold declined', 'Body', 'no-reply@vrcrides.com', ALLOWED)])
        with mock.patch('notifications.services.alert_admins') as alert:
            handle_event(event('Bounce', 'ses-9', bounce={'bounceType': 'Transient', 'bouncedRecipients': []}))
        alert.assert_not_called()
        self.assertEqual(EmailDelivery.objects.get(message_id='ses-9').status, 'bounced')
