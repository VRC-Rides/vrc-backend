"""SES bounce/complaint events from SNS: only signed messages from our topic count."""

import base64
import datetime
import json
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User
from notifications import ses_events

TOPIC = 'arn:aws:sns:us-west-2:111122223333:vrcrides-staging-ses-events'
CERT_URL = 'https://sns.us-west-2.amazonaws.com/SimpleNotificationService-abc.pem'
URL = '/api/notifications/ses-events/'


def _key_and_cert():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'sns.amazonaws.com')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return key, cert


KEY, CERT = _key_and_cert()


def signed(msg, key=KEY, version='2'):
    msg = dict(msg, SignatureVersion=version, SigningCertURL=msg.get('SigningCertURL', CERT_URL))
    algo = hashes.SHA256() if version == '2' else hashes.SHA1()
    msg['Signature'] = base64.b64encode(key.sign(ses_events.canonical(msg), padding.PKCS1v15(), algo)).decode()
    return msg


def bounce(address, kind='Permanent'):
    return {'Type': 'Notification', 'MessageId': 'm1', 'TopicArn': TOPIC, 'Timestamp': '2026-12-28T00:00:00Z',
            'Message': json.dumps({'eventType': 'Bounce', 'bounce': {'bounceType': kind,
                                   'bouncedRecipients': [{'emailAddress': address}]}})}


@override_settings(SES_EVENTS_TOPIC_ARN=TOPIC)
class SesEventsTests(TestCase):
    def setUp(self):
        ses_events._certificate.cache_clear()
        self.user = User.objects.create_user(email='gone@example.com', password='x' * 12)
        self.patch = mock.patch('notifications.ses_events._certificate', return_value=CERT)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def post(self, msg):
        return APIClient().post(URL, json.dumps(msg), content_type='text/plain')

    def suppressed(self):
        self.user.refresh_from_db()
        return self.user.email_suppressed

    def test_signed_permanent_bounce_suppresses_the_address(self):
        self.assertEqual(self.post(signed(bounce('Gone@Example.com'))).status_code, 200)
        self.assertTrue(self.suppressed())

    def test_signature_version_1_works(self):
        self.assertEqual(self.post(signed(bounce('gone@example.com'), version='1')).status_code, 200)
        self.assertTrue(self.suppressed())

    def test_complaint_suppresses(self):
        msg = bounce('gone@example.com')
        msg['Message'] = json.dumps({'eventType': 'Complaint',
                                     'complaint': {'complainedRecipients': [{'emailAddress': 'gone@example.com'}]}})
        self.post(signed(msg))
        self.assertTrue(self.suppressed())

    def test_temporary_bounce_does_not(self):
        self.post(signed(bounce('gone@example.com', 'Transient')))
        self.assertFalse(self.suppressed())

    def test_unsigned_forged_or_tampered_messages_are_refused(self):
        other_key, _ = _key_and_cert()
        self.assertEqual(self.post(bounce('gone@example.com')).status_code, 403)
        self.assertEqual(self.post(signed(bounce('gone@example.com'), key=other_key)).status_code, 403)
        msg = signed(bounce('someone@example.com'))
        msg['Message'] = msg['Message'].replace('someone', 'gone')
        self.assertEqual(self.post(msg).status_code, 403)
        self.assertFalse(self.suppressed())

    def test_other_topic_or_certificate_host_is_refused(self):
        self.assertEqual(self.post(signed(dict(bounce('gone@example.com'), TopicArn=TOPIC + 'x'))).status_code, 403)
        for url in ('https://evil.example.com/x.pem', 'http://sns.us-west-2.amazonaws.com/x.pem',
                    'https://sns.us-west-2.amazonaws.com.evil.com/x.pem'):
            self.assertEqual(self.post(signed(dict(bounce('gone@example.com'), SigningCertURL=url))).status_code,
                             403, url)
        self.assertFalse(self.suppressed())

    @override_settings(SES_EVENTS_TOPIC_ARN='')
    def test_nothing_accepted_without_a_configured_topic(self):
        self.assertEqual(self.post(signed(bounce('gone@example.com'))).status_code, 403)

    def test_subscription_is_confirmed_only_on_sns(self):
        msg = {'Type': 'SubscriptionConfirmation', 'MessageId': 'm2', 'TopicArn': TOPIC, 'Token': 't',
               'Timestamp': '2026-12-28T00:00:00Z', 'Message': 'confirm',
               'SubscribeURL': 'https://sns.us-west-2.amazonaws.com/?Action=ConfirmSubscription&Token=t'}
        with mock.patch('notifications.ses_events.urlopen') as opened:
            self.assertEqual(self.post(signed(msg)).status_code, 200)
            opened.assert_called_once()
            opened.reset_mock()
            bad = signed(dict(msg, SubscribeURL='https://evil.example.com/confirm'))
            self.assertEqual(self.post(bad).status_code, 403)
            opened.assert_not_called()


class SuppressionEndsWithANewAddressTests(TestCase):
    """SES request (finish round): a suppressed address gets no more email until the person changes it."""

    def test_changing_the_address_lifts_the_suppression(self):
        from vrcrides.testing import make_user

        user = make_user('bounced@example.com')
        user.email_suppressed = True
        user.save(update_fields=['email_suppressed'])
        user.first_name = 'Pat'
        user.save(update_fields=['first_name'])
        user.refresh_from_db()
        self.assertTrue(user.email_suppressed)  # other changes keep it
        user.email = 'new-address@example.com'
        user.save(update_fields=['email'])
        user.refresh_from_db()
        self.assertFalse(user.email_suppressed)


class DeliveryTimesTests(TestCase):
    """Finish round: record when we handed each email to SES, when SES accepted it and when the receiving mail
    server took it, so a late email can be traced to our side, SES or the receiver."""

    def test_times_are_recorded_and_reported(self):
        from io import StringIO

        from django.core.management import call_command

        from notifications.models import EmailDelivery
        from notifications.ses_events import handle_event

        row = EmailDelivery.objects.create(message_id='m-1', recipient='someone@example.com', subject='[QA3 01/76] Hi')
        handle_event({'eventType': 'DeliveryDelay', 'mail': {'messageId': 'm-1', 'timestamp': '2026-12-29T10:00:01Z'},
                      'deliveryDelay': {'timestamp': '2026-12-29T10:05:00Z', 'delayType': 'TransientCommunicationFailure'}})
        handle_event({'eventType': 'Delivery', 'mail': {'messageId': 'm-1', 'timestamp': '2026-12-29T10:00:01Z'},
                      'delivery': {'timestamp': '2026-12-29T10:40:00Z', 'processingTimeMillis': 2399000,
                                   'smtpResponse': '250 ok'}})
        row.refresh_from_db()
        self.assertEqual(row.status, 'delivered')
        self.assertEqual(row.accepted_at.isoformat(), '2026-12-29T10:00:01+00:00')
        self.assertEqual(row.delivered_at.isoformat(), '2026-12-29T10:40:00+00:00')
        self.assertEqual(row.first_delay_at.isoformat(), '2026-12-29T10:05:00+00:00')
        self.assertEqual(row.delay_type, 'TransientCommunicationFailure')
        out = StringIO()
        call_command('email_delivery_report', '--subject', '[QA3', '--since-minutes', '100000', '--times', stdout=out)
        text = out.getvalue()
        self.assertIn('[QA3 01/76]', text)
        self.assertIn('SES to receiver 39m59s', text)
        self.assertNotIn('someone@example.com', text)
