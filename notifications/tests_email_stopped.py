"""Email approval round: a bounced or complaining address is stopped automatically and shown to admin; Amazon's
own test addresses may be used on the QA site."""

import json
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import User
from adminops.models import AuditLog
from notifications import ses_events
from notifications.mail import may_use_ses
from notifications.tests_ses_events import CERT, TOPIC, URL, bounce, signed


def complaint(address):
    msg = bounce(address)
    msg['Message'] = json.dumps({'eventType': 'Complaint',
                                 'complaint': {'complainedRecipients': [{'emailAddress': address}]}})
    return msg


@override_settings(SES_EVENTS_TOPIC_ARN=TOPIC)
class EmailStoppedTests(TestCase):
    def setUp(self):
        ses_events._certificate.cache_clear()
        patch = mock.patch('notifications.ses_events._certificate', return_value=CERT)
        patch.start()
        self.addCleanup(patch.stop)
        self.user = User.objects.create_user(email='gone@example.com', password='x' * 12, first_name='Gail')
        self.admin = User.objects.create_user(email='boss@example.com', password='x' * 12, role='admin')

    def post(self, msg):
        return APIClient().post(URL, json.dumps(msg), content_type='text/plain')

    def alerts(self):
        return AuditLog.objects.filter(action__startswith='alert:', metadata__kind='email_stopped',
                                       metadata__user_id=str(self.user.id))

    def test_bounce_records_the_reason_and_alerts_admin_once(self):
        self.post(signed(bounce('gone@example.com')))
        self.post(signed(bounce('gone@example.com')))
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_suppressed)
        self.assertEqual(self.user.email_suppressed_reason, 'bounce')
        self.assertIsNotNone(self.user.email_suppressed_at)
        self.assertEqual(self.alerts().count(), 1)

    def test_complaint_records_spam(self):
        self.post(signed(complaint('gone@example.com')))
        self.user.refresh_from_db()
        self.assertEqual(self.user.email_suppressed_reason, 'complaint')
        self.assertEqual(self.alerts().count(), 1)

    def test_admin_people_list_shows_and_filters_stopped_addresses(self):
        self.post(signed(complaint('gone@example.com')))
        client = APIClient()
        client.force_authenticate(self.admin)
        rows = client.get('/api/admin/people/?state=email_stopped').json()['results']
        self.assertEqual([r['id'] for r in rows], [str(self.user.id)])
        self.assertEqual(rows[0]['email_stopped'], 'Marked our email as spam')
        person = client.get(f'/api/admin/people/{self.user.id}/').json()
        self.assertEqual(person['email_stopped'], 'Marked our email as spam')

    def test_alert_closes_when_the_address_is_changed(self):
        from adminops.alerts import resolution

        self.post(signed(bounce('gone@example.com')))
        alert = self.alerts().get()
        self.assertEqual(resolution(alert), '')
        self.user.email = 'new@example.com'
        self.user.save()
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_suppressed)
        self.assertEqual(self.user.email_suppressed_reason, '')
        self.assertTrue(resolution(alert))


class SimulatorAddressTests(TestCase):
    @override_settings(QA_EMAIL_ALLOW=[])
    def test_amazon_test_addresses_are_allowed_on_qa_only(self):
        self.assertTrue(may_use_ses('bounce@simulator.amazonses.com'))
        self.assertTrue(may_use_ses('Complaint@Simulator.AmazonSES.com'))
        self.assertFalse(may_use_ses('someone@example.com'))
        self.assertFalse(may_use_ses('bounce@simulator.amazonses.com.example.com'))
        with mock.patch('notifications.mail.is_production', return_value=True):
            self.assertTrue(may_use_ses('someone@example.com'))


class LateDeliveryEventTests(TestCase):
    """A delivery notice that arrives after the complaint never hides the complaint."""

    def test_delivered_after_complaint_keeps_complained(self):
        from notifications.models import EmailDelivery

        row = EmailDelivery.objects.create(message_id='m-1', recipient='x@example.com', subject='Hi')
        ses_events.record_delivery({'mail': {'messageId': 'm-1'}, 'complaint': {}}, 'Complaint')
        ses_events.record_delivery({'mail': {'messageId': 'm-1'}, 'delivery': {}}, 'Delivery')
        row.refresh_from_db()
        self.assertEqual(row.status, 'complained')
