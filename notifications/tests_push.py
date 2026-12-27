"""Push notifications (Expo): devices, per-user settings, which events push, trip reminders."""

import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from bookings.models import Booking
from notifications.models import NotificationPreference, PushDevice
from notifications.services import notify
from vrcrides.testing import days_from_now, make_user, owner_with_car

TOKEN = 'ExponentPushToken[abc123]'


class _Resp:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def expo_ok(n=1):
    return _Resp({'data': [{'status': 'ok', 'id': f'id{i}'} for i in range(n)]})


class DeviceApiTests(APITestCase):
    def setUp(self):
        self.user = make_user()
        self.client.force_authenticate(self.user)

    def test_register_is_idempotent_and_moves_a_token_to_the_new_user(self):
        self.assertEqual(self.client.post('/api/push/devices/', {'token': TOKEN, 'platform': 'android'}).status_code, 201)
        self.assertEqual(self.client.post('/api/push/devices/', {'token': TOKEN, 'platform': 'android'}).status_code, 200)
        self.assertEqual(PushDevice.objects.count(), 1)
        other = make_user()
        self.client.force_authenticate(other)
        self.client.post('/api/push/devices/', {'token': TOKEN, 'platform': 'android'})
        self.assertEqual(PushDevice.objects.get().user, other)

    def test_rejects_non_expo_tokens(self):
        response = self.client.post('/api/push/devices/', {'token': 'not-a-token', 'platform': 'ios'})
        self.assertEqual(response.status_code, 400)

    def test_remove_only_own_device(self):
        PushDevice.objects.create(user=make_user(), token=TOKEN, platform='ios')
        self.client.post('/api/push/devices/remove/', {'token': TOKEN})
        self.assertEqual(PushDevice.objects.count(), 1)
        PushDevice.objects.update(user=self.user)
        self.assertEqual(self.client.post('/api/push/devices/remove/', {'token': TOKEN}).status_code, 204)
        self.assertEqual(PushDevice.objects.count(), 0)

    def test_settings_defaults_and_update(self):
        data = self.client.get('/api/account/notification-settings/').data
        self.assertEqual(data, {'push_booking_requests': True, 'push_booking_updates': True, 'push_messages': True,
                                'push_offers': True, 'push_trip_reminders': True})
        data = self.client.patch('/api/account/notification-settings/', {'push_messages': False}, format='json').data
        self.assertFalse(data['push_messages'])
        self.assertFalse(NotificationPreference.objects.get(user=self.user).push_messages)


@override_settings(PUSH_ENABLED=True)
class PushDeliveryTests(APITestCase):
    def setUp(self):
        self.user = make_user()
        PushDevice.objects.create(user=self.user, token=TOKEN, platform='android')

    def _notify(self, event, **ctx):
        with patch('notifications.push.urlopen', return_value=expo_ok()) as call:
            with self.captureOnCommitCallbacks(execute=True):
                notify(user=self.user, event=event, context=ctx)
        return call

    def test_booking_request_pushes_with_a_deep_link(self):
        call = self._notify('owner_booking_request', booking_id=7, vehicle_name='1977 Corvette',
                            start_date='2027-01-02', end_date='2027-01-04')
        self.assertEqual(call.call_count, 1)
        body = json.loads(call.call_args[0][0].data)
        self.assertEqual(body[0]['to'], TOKEN)
        self.assertEqual(body[0]['data'], {'type': 'booking_request', 'url': '/booking/7'})
        self.assertIn('1977 Corvette', body[0]['title'])

    def test_message_and_offer_links(self):
        body = json.loads(self._notify('new_message', conversation_id=45, sender='Sam', preview='Hi').call_args[0][0].data)
        self.assertEqual(body[0]['data'], {'type': 'message', 'url': '/messages/45'})
        body = json.loads(self._notify('offer_received', listing_id=9, listing_title='Bronco', currency='USD',
                                       amount='1').call_args[0][0].data)
        self.assertEqual(body[0]['data'], {'type': 'offer', 'url': '/listing/9'})

    def test_saved_search_match_pushes_and_opens_saved_searches(self):
        # The search's own Alerts switch is the setting, so no general push setting turns it off.
        NotificationPreference.objects.create(user=self.user, push_offers=False, push_booking_updates=False)
        call = self._notify('saved_search_match', count=2, name='Boise convertibles', path='/vehicles')
        self.assertEqual(call.call_count, 1)
        body = json.loads(call.call_args[0][0].data)
        self.assertEqual(body[0]['data'], {'type': 'saved_search_match', 'url': '/saved-searches'})
        self.assertIn('Boise convertibles', body[0]['body'])

    def test_respects_settings(self):
        NotificationPreference.objects.create(user=self.user, push_messages=False)
        call = self._notify('new_message', conversation_id=45, sender='Sam', preview='Hi')
        self.assertEqual(call.call_count, 0)

    def test_events_that_do_not_push(self):
        self.assertEqual(self._notify('verification_submitted', kind='owner').call_count, 0)

    def test_unregistered_device_is_removed(self):
        answer = _Resp({'data': [{'status': 'error', 'details': {'error': 'DeviceNotRegistered'}}]})
        with patch('notifications.push.urlopen', return_value=answer):
            with self.captureOnCommitCallbacks(execute=True):
                notify(user=self.user, event='new_message', context={'conversation_id': 1})
        self.assertFalse(PushDevice.objects.exists())

    def test_push_failure_never_breaks_the_caller(self):
        with patch('notifications.push.urlopen', side_effect=OSError('down')):
            with self.captureOnCommitCallbacks(execute=True):
                task = notify(user=self.user, event='new_message', context={'conversation_id': 1})
        self.assertIsNotNone(task)

    @override_settings(PUSH_ENABLED=False)
    def test_off_unless_enabled(self):
        self.assertEqual(self._notify('new_message', conversation_id=1).call_count, 0)


@override_settings(PUSH_ENABLED=True)
class TripReminderTests(APITestCase):
    def test_reminder_once_for_trips_starting_within_a_day(self):
        from bookings.tasks import send_trip_reminders

        owner, org, car = owner_with_car()
        renter = make_user()
        PushDevice.objects.create(user=renter, token=TOKEN, platform='ios')
        soon = days_from_now(0, hours=20)
        booking = Booking.objects.create(user=renter, vehicle=car, start_at=soon, end_at=soon + timedelta(days=1),
                                         status=Booking.Status.CONFIRMED, total_amount=Decimal('100'), currency='USD')
        later = days_from_now(5)
        Booking.objects.create(user=renter, vehicle=car, start_at=later, end_at=later + timedelta(days=1),
                               status=Booking.Status.CONFIRMED, total_amount=Decimal('100'), currency='USD')
        with patch('notifications.push.urlopen', return_value=expo_ok()) as call:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(send_trip_reminders(), 1)
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(send_trip_reminders(), 0)
        pushed = [json.loads(c[0][0].data)[0] for c in call.call_args_list]
        self.assertEqual([p['data'] for p in pushed], [{'type': 'trip_reminder', 'url': f'/booking/{booking.id}'}])
        booking.refresh_from_db()
        self.assertIsNotNone(booking.reminder_sent_at)
        self.assertLess(booking.reminder_sent_at, timezone.now() + timedelta(seconds=1))
