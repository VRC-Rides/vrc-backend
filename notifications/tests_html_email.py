"""Every user-facing email also carries a branded HTML version with the same main link."""

import re
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from accounts.emails import send_password_changed, send_verification
from notifications.emails import BUILDERS, SIMPLE, render
from notifications.html_email import build_html
from notifications.models import NotificationTask
from notifications.tasks import deliver_notification
from vrcrides.testing import make_user

CTX = {
    'first_name': 'Sam', 'booking_id': 42, 'vehicle_name': '1977 Chevrolet Corvette', 'start_date': '2027-05-01',
    'end_date': '2027-05-04', 'currency': 'USD', 'amount': '510.00', 'total_amount': '510.00', 'reason': 'expired',
    'cancelled_by': 'renter', 'kind': 'driver', 'sender': 'Alex', 'preview': 'Is it free that weekend?',
    'conversation_id': 7, 'listing_title': '1977 Cadillac DeVille Coupe', 'listing_id': 9, 'count': 2,
    'name': 'Corvettes', 'path': '/vehicles?make=Chevrolet', 'rating': 5, 'window_minutes': 60,
    'subject': 'Check payouts', 'body': 'Something needs a look.',
}
URL = re.compile(r'https?://[^\s<>"\']+')


def assert_html_ok(case, subject, text, html):
    case.assertIn('VRC Rides', html)
    case.assertNotRegex(html, r'\{\{|\}\}|\{%|%\}')
    case.assertNotIn('None', html)
    case.assertNotRegex(html, r'<img|src=["\']http')  # no remote images
    link = URL.search(text)
    if link:
        url = link.group(0).rstrip('.,;:)')
        case.assertIn(f'href="{url.replace("&", "&amp;")}"', html)
        case.assertIn('bgcolor="#801E23"', html)  # the main link is a button


@override_settings(FRONTEND_BASE_URL='https://vrcrides.example')
class HtmlEmailContentTests(TestCase):
    def test_every_event_renders_html_with_its_main_link(self):
        for event in [*BUILDERS, *SIMPLE]:
            subject, text = render(event, dict(CTX))
            assert_html_ok(self, subject, text, build_html(subject, text))

    def test_button_label_comes_from_the_link(self):
        subject, text = render('booking_created', dict(CTX))
        html = build_html(subject, text)
        self.assertIn('>Complete payment</a>', html)
        subject, text = render('new_message', dict(CTX))
        self.assertIn('>Read message</a>', build_html(subject, text))

    def test_email_without_link_has_no_button(self):
        subject, text = render('kyc_denied', dict(CTX))
        html = build_html(subject, text)
        self.assertNotIn('bgcolor="#801E23"', html)

    def test_user_text_is_escaped(self):
        html = build_html('s', 'Hi,\n\n<script>alert(1)</script> & more\n\nhttps://vrcrides.example/x?a=1&b=2\n\n— VRC Rides')
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('href="https://vrcrides.example/x?a=1&amp;b=2"', html)

    def test_wordmark_footer_and_no_invented_contact_details(self):
        subject, text = render('payment_succeeded', dict(CTX))
        html = build_html(subject, text)
        self.assertIn('You are receiving this email because', html)
        self.assertNotRegex(html, r'\d{3}[-. ]\d{3}[-. ]\d{4}')


@override_settings(FRONTEND_BASE_URL='https://vrcrides.example')
class HtmlEmailSendingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user('sam@test.com', first_name='Sam')

    def test_notification_goes_out_as_text_plus_html(self):
        for event in ('booking_created', 'offer_received', 'kyc_denied'):
            NotificationTask.objects.all().delete()
            mail.outbox.clear()
            task = NotificationTask.objects.create(
                user=self.user, channel='email', payload={'event': event, 'to': 'sam@test.com', 'context': dict(CTX)})
            deliver_notification(task.id)
            self.assertEqual(len(mail.outbox), 1, event)
            msg = mail.outbox[0]
            expected_subject, expected_text = render(event, dict(CTX))
            self.assertEqual(msg.subject, expected_subject)
            self.assertEqual(msg.body, expected_text)  # plain text unchanged
            self.assertEqual([a[1] for a in msg.alternatives], ['text/html'])
            assert_html_ok(self, msg.subject, msg.body, msg.alternatives[0][0])

    def test_verification_and_password_emails_have_html_with_the_link(self):
        from accounts.tasks import send_password_reset_for

        with patch('accounts.emails.transaction.on_commit', side_effect=lambda fn, *a, **k: fn()):
            send_verification(self.user)
            send_password_changed(self.user)
        self.assertTrue(send_password_reset_for('sam@test.com'))
        self.assertEqual(len(mail.outbox), 3)
        for msg in mail.outbox:
            self.assertEqual([a[1] for a in msg.alternatives], ['text/html'], msg.subject)
            assert_html_ok(self, msg.subject, msg.body, msg.alternatives[0][0])
        verify, changed, reset = mail.outbox
        self.assertIn('>Confirm email address</a>', verify.alternatives[0][0])
        self.assertIn('>Choose a new password</a>', reset.alternatives[0][0])
        self.assertNotIn('bgcolor="#801E23"', changed.alternatives[0][0])
