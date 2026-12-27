"""Push notifications through the Expo push service (the mobile app's Expo push tokens).

Off unless PUSH_ENABLED. Which events push, under which user setting, and where a tap
leads in the app (data.url = an app route) is listed in PUSH_EVENTS. Delivery runs in a
Celery task after commit and never breaks the request that triggered it.
"""

import json
import logging
from urllib.request import Request, urlopen

from celery import shared_task
from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = 'https://exp.host/--/api/v2/push/send'

# event -> (setting field, data.type, app route template). A field of None means the event has its own
# switch elsewhere (a saved search's Alerts switch), so no general push setting applies.
PUSH_EVENTS = {
    'owner_booking_request': ('push_booking_requests', 'booking_request', '/booking/{booking_id}'),
    'booking_accepted': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'booking_declined': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'booking_expired': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'booking_cancelled': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'owner_booking_cancelled': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'owner_booking_confirmed': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'insurance_verified': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'insurance_rejected': ('push_booking_updates', 'booking_update', '/booking/{booking_id}'),
    'new_message': ('push_messages', 'message', '/messages/{conversation_id}'),
    'offer_received': ('push_offers', 'offer', '/listing/{listing_id}'),
    'offer_countered': ('push_offers', 'offer', '/listing/{listing_id}'),
    'offer_accepted_buyer': ('push_offers', 'offer', '/listing/{listing_id}'),
    'offer_accepted_seller': ('push_offers', 'offer', '/listing/{listing_id}'),
    'offer_declined': ('push_offers', 'offer', '/listing/{listing_id}'),
    'trip_reminder': ('push_trip_reminders', 'trip_reminder', '/booking/{booking_id}'),
    'owner_trip_reminder': ('push_trip_reminders', 'trip_reminder', '/booking/{booking_id}'),
    'saved_search_match': (None, 'saved_search_match', '/saved-searches'),
}


class _Blank(dict):
    def __missing__(self, key):
        return ''


def wants(user, field: str) -> bool:
    from .models import NotificationPreference

    prefs = NotificationPreference.objects.filter(user=user).only(field).first()
    return True if prefs is None else bool(getattr(prefs, field))


def queue_push(user, event: str, context: dict) -> None:
    """Called by notify(): push if enabled, the event pushes, the user wants it and has a device."""
    if not getattr(settings, 'PUSH_ENABLED', False) or event not in PUSH_EVENTS:
        return
    field, kind, route = PUSH_EVENTS[event]
    from .models import PushDevice

    if not PushDevice.objects.filter(user=user).exists() or (field and not wants(user, field)):
        return
    from .emails import SIMPLE, _with_lines, prepare

    subject, body, _link = SIMPLE.get(event, (event.replace('_', ' ').capitalize(), '', ''))
    ctx = _Blank({k: ('' if v is None else v) for k, v in _with_lines(prepare(context)).items()})
    title = subject.format_map(ctx)[:120]
    text = body.format_map(ctx)[:240]
    data = {'type': kind, 'url': route.format_map(ctx)}
    user_id = user.pk

    def _send():
        try:
            deliver_push.delay(str(user_id), title, text, data)
        except Exception:  # noqa: BLE001 - broker down: push is best effort
            logger.exception('Could not queue a push notification')

    transaction.on_commit(_send)


@shared_task
def deliver_push(user_id: str, title: str, body: str, data: dict) -> int:
    from .models import PushDevice

    devices = list(PushDevice.objects.filter(user_id=user_id))
    if not devices:
        return 0
    messages = [{'to': d.token, 'title': title, 'body': body, 'data': data, 'sound': 'default',
                 'channelId': 'default'} for d in devices]
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if getattr(settings, 'EXPO_ACCESS_TOKEN', ''):
        headers['Authorization'] = f'Bearer {settings.EXPO_ACCESS_TOKEN}'
    try:
        request = Request(EXPO_PUSH_URL, data=json.dumps(messages).encode(), headers=headers, method='POST')
        with urlopen(request, timeout=10) as response:  # noqa: S310 - fixed https URL
            tickets = json.loads(response.read()).get('data') or []
    except Exception:  # noqa: BLE001
        logger.warning('Expo push request failed')
        return 0
    sent = 0
    for device, ticket in zip(devices, tickets):
        if ticket.get('status') == 'ok':
            sent += 1
        elif (ticket.get('details') or {}).get('error') == 'DeviceNotRegistered':
            device.delete()  # app uninstalled or token rotated
    return sent
