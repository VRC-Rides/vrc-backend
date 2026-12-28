"""Email delivery: SES only for the QA allow list outside production; everyone else stays in the test mailbox."""

from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase, override_settings

from accounts.models import User
from notifications.mail import RoutingEmailBackend

ALLOWED = ['srini@example.com', 'owner@example.org']


def _backend():
    backend = RoutingEmailBackend()
    backend._ses = mock.Mock()
    backend._mailbox = mock.Mock()
    backend._mailbox.send_messages.side_effect = lambda msgs: len(msgs)
    return backend


def _ses_recipients(backend):
    return [c.kwargs['Destination']['ToAddresses'] for c in backend._ses.send_email.call_args_list]


@override_settings(ENVIRONMENT='staging', QA_EMAIL_ALLOW=ALLOWED, EMAIL_REPLY_TO='vrcrides@gmail.com',
                   SES_CONFIGURATION_SET='vrcrides-staging')
class QaAllowListTests(TestCase):
    def test_allowed_address_goes_through_ses_with_reply_to_and_configuration_set(self):
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'VRC Rides <no-reply@vrcrides.com>', ['Srini@Example.com'])])
        self.assertEqual(_ses_recipients(b), [['Srini@Example.com']])
        call = b._ses.send_email.call_args.kwargs
        self.assertEqual(call['ConfigurationSetName'], 'vrcrides-staging')
        self.assertIn(b'Reply-To: vrcrides@gmail.com', call['Content']['Raw']['Data'])
        b._mailbox.send_messages.assert_not_called()

    def test_any_other_address_stays_in_the_test_mailbox(self):
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['stranger@gmail.com'])])
        b._ses.send_email.assert_not_called()
        sent = b._mailbox.send_messages.call_args.args[0]
        self.assertEqual(sent[0].to, ['stranger@gmail.com'])

    def test_mixed_recipients_are_split_and_cc_bcc_never_ride_along(self):
        b = _backend()
        msg = EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['srini@example.com', 'stranger@gmail.com'],
                           cc=['cc@gmail.com'], bcc=['owner@example.org', 'hidden@gmail.com'])
        b.send_messages([msg])
        self.assertEqual(sorted(_ses_recipients(b)), [['owner@example.org'], ['srini@example.com']])
        for call in b._ses.send_email.call_args_list:
            raw = call.kwargs['Content']['Raw']['Data']
            self.assertNotIn(b'stranger@gmail.com', raw)
            self.assertNotIn(b'cc@gmail.com', raw)
            self.assertNotIn(b'hidden@gmail.com', raw)
        to_mailbox = b._mailbox.send_messages.call_args.args[0][0]
        self.assertEqual(sorted(to_mailbox.to), ['cc@gmail.com', 'hidden@gmail.com', 'stranger@gmail.com'])

    @override_settings(QA_EMAIL_ALLOW=[])
    def test_empty_allow_list_sends_nothing_through_ses(self):
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['srini@example.com'])])
        b._ses.send_email.assert_not_called()

    def test_suppressed_address_is_not_sent_through_ses(self):
        User.objects.create_user(email='srini@example.com', password='x' * 12, email_suppressed=True)
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['srini@example.com'])])
        b._ses.send_email.assert_not_called()

    @override_settings(ENVIRONMENT='development')
    def test_development_uses_the_allow_list_too(self):
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['someone@gmail.com'])])
        b._ses.send_email.assert_not_called()

    def test_a_real_notification_to_a_stranger_never_reaches_ses(self):
        """End to end through notify() and the Celery task: only the allow-listed address uses SES."""
        from notifications.services import notify

        stranger = User.objects.create_user(email='stranger@gmail.com', password='x' * 12)
        allowed = User.objects.create_user(email='srini@example.com', password='x' * 12)
        ses = mock.Mock()
        with override_settings(EMAIL_BACKEND='notifications.mail.RoutingEmailBackend', EMAIL_HOST='mailpit',
                               CELERY_TASK_ALWAYS_EAGER=True), \
                mock.patch('notifications.mail._ses_client', return_value=ses), \
                mock.patch('notifications.mail.SmtpBackend.send_messages', side_effect=lambda m: len(m)) as smtp, \
                self.captureOnCommitCallbacks(execute=True):
            notify(user=stranger, event='kyc_approved', context={})
            notify(user=allowed, event='kyc_approved', context={})
        self.assertEqual([c.kwargs['Destination']['ToAddresses'] for c in ses.send_email.call_args_list],
                         [['srini@example.com']])
        self.assertEqual([m.to for call in smtp.call_args_list for m in call.args[0]], [['stranger@gmail.com']])


@override_settings(ENVIRONMENT='production', QA_EMAIL_ALLOW=[])
class ProductionTests(TestCase):
    def test_production_sends_every_recipient_through_ses(self):
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['anyone@gmail.com'])])
        self.assertEqual(_ses_recipients(b), [['anyone@gmail.com']])


    def test_suppressed_address_with_a_display_name_is_still_skipped(self):
        User.objects.create_user(email='gone@example.com', password='x' * 12, email_suppressed=True)
        b = _backend()
        b.send_messages([EmailMessage('Hi', 'Body', 'x@vrcrides.com', ['Gone Person <Gone@Example.com>'])])
        b._ses.send_email.assert_not_called()

    @override_settings(ENVIRONMENT='prod')
    def test_any_name_other_than_staging_or_development_counts_as_the_live_site(self):
        from notifications.mail import is_production
        self.assertTrue(is_production())


class LocmemStillWorksTests(TestCase):
    def test_tests_keep_using_the_locmem_backend(self):
        mail.send_mail('s', 'b', 'x@vrcrides.com', ['a@example.com'])
        self.assertEqual(len(mail.outbox), 1)
