"""The public contact form: POST /api/contact/."""

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User
from adminops.models import ContactMessage

URL = '/api/contact/'
GOOD = {
    'name': 'Pat Doe',
    'email': 'pat@example.com',
    'topic': 'renting',
    'message': 'How early can I pick up the Mustang on a Saturday?',
}


@override_settings(SUPPORT_EMAIL='support@example.com', CELERY_TASK_ALWAYS_EAGER=True)
class ContactFormTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_valid_message_is_saved_and_emailed_to_support_with_reply_to(self):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(URL, GOOD, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        msg = ContactMessage.objects.get()
        self.assertEqual((msg.name, msg.email, msg.topic), ('Pat Doe', 'pat@example.com', 'renting'))
        self.assertIsNone(msg.user)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ['support@example.com'])
        self.assertEqual(sent.reply_to, ['pat@example.com'])
        self.assertIn('How early can I pick up', sent.body)
        # The response does not echo the message back.
        self.assertEqual(res.json(), {'ok': True})

    def test_signed_in_sender_is_linked(self):
        user = User.objects.create_user(email='u1@example.com', password='x-Long-pass-1')
        self.client.force_authenticate(user)
        res = self.client.post(URL, GOOD, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(ContactMessage.objects.get().user, user)

    def test_invalid_input_is_rejected(self):
        for bad in (
            {**GOOD, 'email': 'not-an-email'},
            {**GOOD, 'message': 'short'},
            {**GOOD, 'message': 'x' * 5001},
            {**GOOD, 'name': ''},
            {**GOOD, 'topic': 'bitcoin'},
        ):
            res = self.client.post(URL, bad, format='json')
            self.assertEqual(res.status_code, 400, bad)
        self.assertFalse(ContactMessage.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_honeypot_field_looks_accepted_but_nothing_is_saved_or_sent(self):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(URL, {**GOOD, 'website': 'http://spam.example'}, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertFalse(ContactMessage.objects.exists())
        self.assertEqual(mail.outbox, [])

    @override_settings(SUPPORT_EMAIL='')
    def test_saved_even_when_no_support_address_is_configured(self):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(URL, GOOD, format='json')
        self.assertEqual(res.status_code, 201)
        self.assertTrue(ContactMessage.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_rate_limited(self):
        from unittest import mock

        from adminops.views import ContactThrottle

        with mock.patch.object(ContactThrottle, 'THROTTLE_RATES', {'contact': '2/hour'}):
            codes = [self.client.post(URL, GOOD, format='json').status_code for _ in range(3)]
        self.assertEqual(codes, [201, 201, 429])

    def test_only_post_is_allowed(self):
        self.assertEqual(self.client.get(URL).status_code, 405)

    def test_deleting_the_account_deletes_its_contact_messages(self):
        user = User.objects.create_user(email='u2@example.com', password='x-Long-pass-1')
        ContactMessage.objects.create(user=user, name='U', email=user.email, topic='other', message='Hello there, a question.')
        user.delete()
        self.assertFalse(ContactMessage.objects.exists())
