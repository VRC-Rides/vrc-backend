"""SES bounce and complaint events, delivered by Amazon SNS (POST /api/notifications/ses-events/).

Every message is checked before anything is done with it:
- it comes from our topic (SES_EVENTS_TOPIC_ARN);
- its signing certificate is an https URL on sns.<region>.amazonaws.com, and the signature (SignatureVersion 1:
  SHA1, 2: SHA256) over SNS's canonical fields verifies with that certificate.
A subscription request is confirmed by visiting its SubscribeURL (again only on sns.<region>.amazonaws.com).
A permanent bounce or a complaint marks the address suppressed (User.email_suppressed): no more real email goes to
it (notifications/mail.py). SES's own suppression list stops it too (deploy/aws/ses.sh).
"""

import base64
import json
import logging
import re
from functools import lru_cache
from urllib.parse import urlparse
from urllib.request import urlopen

from django.conf import settings
from django.db.models import Q
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

SNS_HOST = re.compile(r'^sns\.[a-z0-9-]+\.amazonaws\.com$')
NOTIFICATION_KEYS = ('Message', 'MessageId', 'Subject', 'Timestamp', 'TopicArn', 'Type')
SUBSCRIPTION_KEYS = ('Message', 'MessageId', 'SubscribeURL', 'Timestamp', 'Token', 'TopicArn', 'Type')


def _is_sns_url(url: str) -> bool:
    u = urlparse(url or '')
    return u.scheme == 'https' and bool(SNS_HOST.match(u.hostname or '')) and not u.username and u.port in (None, 443)


@lru_cache(maxsize=8)
def _certificate(url: str):
    from cryptography import x509

    with urlopen(url, timeout=10) as r:  # noqa: S310 - https on sns.*.amazonaws.com only (checked by the caller)
        return x509.load_pem_x509_certificate(r.read())


def canonical(msg: dict) -> bytes:
    keys = NOTIFICATION_KEYS if msg.get('Type') == 'Notification' else SUBSCRIPTION_KEYS
    return ''.join(f'{k}\n{msg[k]}\n' for k in keys if k in msg).encode()


def verify(msg: dict) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    topic = settings.SES_EVENTS_TOPIC_ARN
    if not topic or msg.get('TopicArn') != topic:
        return False
    cert_url = msg.get('SigningCertURL') or msg.get('SigningCertUrl') or ''
    if not _is_sns_url(cert_url) or not urlparse(cert_url).path.endswith('.pem'):
        return False
    algorithm = {'1': hashes.SHA1(), '2': hashes.SHA256()}.get(str(msg.get('SignatureVersion')))
    if algorithm is None:
        return False
    try:
        signature = base64.b64decode(msg.get('Signature') or '')
        _certificate(cert_url).public_key().verify(signature, canonical(msg), padding.PKCS1v15(), algorithm)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
    except Exception:  # noqa: BLE001 - certificate fetch failed: treat as unverified
        logger.warning('SNS certificate could not be checked')
        return False


STOPPED_WORDS = {'bounce': 'The address bounced', 'complaint': 'Marked our email as spam'}


def suppress(addresses, reason: str = 'bounce') -> int:
    """Stop real email to these addresses (User.email_suppressed) and tell the admins once per account."""
    from django.utils import timezone

    from accounts.models import User

    count = 0
    for address in {a.strip().lower() for a in addresses if a}:
        users = list(User.objects.filter(Q(email__iexact=address) | Q(guest_email__iexact=address)))
        for user in users:
            if user.email_suppressed:
                continue
            User.objects.filter(pk=user.pk).update(email_suppressed=True, email_suppressed_reason=reason,
                                                   email_suppressed_at=timezone.now())
            count += 1
            from .services import alert_admins

            who = 'a guest' if user.is_guest else (f'{user.first_name} {user.last_name}'.strip() or 'an account')
            why = ('Amazon reported that an email to this address bounced for good' if reason == 'bounce'
                   else 'The person marked one of our emails as spam')
            alert_admins(subject='Emails to an account were stopped',
                         body=f'{why}. No more email goes to {who} until the address is changed.',
                         metadata={'kind': 'email_stopped', 'user_id': str(user.pk), 'reason': reason})
    return count


_STATUS = {'Delivery': 'delivered', 'DeliveryDelay': 'delayed', 'Bounce': 'bounced', 'Complaint': 'complained',
           'Reject': 'rejected', 'Rendering Failure': 'failed'}


ALERT_SUBJECTS = ('[Admin]', '[VRC Rides alert]')  # admin alerts to accounts and to the alert list


def _record_times(message_id: str, event: dict, status: str, detail: dict) -> None:
    from django.utils.dateparse import parse_datetime

    from .models import EmailDelivery

    def when(value):
        return parse_datetime(value) if isinstance(value, str) else None

    accepted = when((event.get('mail') or {}).get('timestamp'))
    rows = EmailDelivery.objects.filter(message_id=message_id)
    if accepted:
        rows.filter(accepted_at__isnull=True).update(accepted_at=accepted)
    if status == 'delivered' and when(detail.get('timestamp')):
        rows.update(delivered_at=when(detail['timestamp']))
    if status == 'delayed':
        rows.filter(first_delay_at__isnull=True).update(first_delay_at=when(detail.get('timestamp')) or accepted,
                                                        delay_type=str(detail.get('delayType') or '')[:60])


def record_delivery(event: dict, kind: str) -> None:
    """Update the delivery record of this message; a real email that did not arrive alerts the admins."""
    from .models import EmailDelivery

    status = _STATUS.get(kind)
    message_id = (event.get('mail') or {}).get('messageId') or ''
    if not status or not message_id:
        return
    detail = event.get('bounce') or event.get('reject') or event.get('deliveryDelay') or event.get('delivery') or {}
    rows = EmailDelivery.objects.filter(message_id=message_id)
    if status == 'delayed':
        rows = rows.exclude(status__in=('delivered', 'bounced', 'complained', 'rejected'))
    elif status == 'delivered':
        # SES may report the delivery after a complaint about the same email: keep the complaint.
        rows = rows.exclude(status='complained')
    changed = rows.update(status=status, detail=json.dumps(detail)[:2000])
    _record_times(message_id, event, status, detail)
    row = EmailDelivery.objects.filter(message_id=message_id).first()
    # Never alert about an alert that did not arrive (no loop).
    if changed and status in ('bounced', 'rejected', 'failed') and not row.subject.startswith(ALERT_SUBJECTS):
        from .services import alert_admins

        alert_admins(subject='An email did not arrive',
                     body=f'"{row.subject}" was {row.get_status_display().lower()} by the receiving side or SES.',
                     metadata={'email_delivery_id': row.id, 'notification_id': row.notification_id})


def handle_event(event: dict) -> int:
    kind = event.get('eventType') or event.get('notificationType')
    record_delivery(event, kind)
    if kind == 'Bounce' and (event.get('bounce') or {}).get('bounceType') == 'Permanent':
        return suppress((r.get('emailAddress') for r in event['bounce'].get('bouncedRecipients', [])), 'bounce')
    if kind == 'Complaint':
        return suppress((r.get('emailAddress') for r in (event.get('complaint') or {}).get('complainedRecipients', [])),
                        'complaint')
    return 0


class SesEventsView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = []

    def post(self, request):
        try:
            msg = json.loads(request.body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return Response(status=400)
        if not isinstance(msg, dict) or not verify(msg):
            return Response(status=403)
        if msg.get('Type') == 'SubscriptionConfirmation':
            url = msg.get('SubscribeURL', '')
            if not _is_sns_url(url):
                return Response(status=403)
            with urlopen(url, timeout=10):  # noqa: S310 - https on sns.*.amazonaws.com only
                pass
            return Response({'ok': True})
        if msg.get('Type') == 'Notification':
            try:
                handle_event(json.loads(msg.get('Message') or '{}'))
            except ValueError:
                return Response(status=400)
        return Response({'ok': True})
