"""Email delivery through Amazon SES, with the QA allow list.

EMAIL_DELIVERY=ses selects this backend. Messages go out through SES v2 (boto3), signed with the server's own
AWS role (the EC2 instance role); no AWS user or access key exists for email.

- Production sends every message through SES.
- Any other environment (the QA site, development) sends through SES ONLY to the addresses in QA_EMAIL_ALLOW;
  every other recipient goes to the test mailbox (EMAIL_HOST, Mailpit). An empty allow list sends nothing
  through SES. One message with mixed recipients is split, so an allowed address never carries others along.
- Every message gets Reply-To EMAIL_REPLY_TO (vrcrides@gmail.com) unless it already has one.
- Addresses SES reported as bounced or complaining (User.email_suppressed) are skipped for SES.
"""

import copy
import logging
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.backends.smtp import EmailBackend as SmtpBackend

logger = logging.getLogger(__name__)


def allow_list() -> set[str]:
    return {a.strip().lower() for a in getattr(settings, 'QA_EMAIL_ALLOW', []) if a.strip()}


SIMULATOR_DOMAIN = 'simulator.amazonses.com'


def is_amazon_test_address(address: str) -> bool:
    """Amazon's own test addresses (bounce@, complaint@, success@simulator.amazonses.com): no person gets them, so
    the QA site may send to them to check bounce and complaint handling."""
    return address.strip().lower().rsplit('@', 1)[-1] == SIMULATOR_DOMAIN


def is_production() -> bool:
    """Same rule as vrcrides.environment: anything other than staging or development is the live site."""
    from accounts.backends import qa_accounts_allowed

    return not qa_accounts_allowed()


def may_use_ses(address: str) -> bool:
    """True when this address may receive real email through SES in this environment."""
    address = parseaddr(address or '')[1].strip().lower()
    if not address:
        return False
    if not is_production() and address not in allow_list() and not is_amazon_test_address(address):
        return False
    from django.db.models import Q

    from accounts.models import User

    return not User.objects.filter(Q(email__iexact=address) | Q(guest_email__iexact=address),
                                   email_suppressed=True).exists()


def _with_recipients(message, recipients: list[str]):
    clone = copy.copy(message)
    clone.to, clone.cc, clone.bcc = list(recipients), [], []
    return clone


def _ses_client():
    import boto3

    return boto3.client('sesv2', region_name=settings.SES_REGION)


class RoutingEmailBackend(BaseEmailBackend):
    """SES for allowed recipients, the test mailbox for everyone else (see the module docstring)."""

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        self._mailbox = SmtpBackend(fail_silently=fail_silently) if getattr(settings, 'EMAIL_HOST', '') else None
        self._ses = None

    def _send_ses(self, message) -> None:
        from .models import EmailDelivery

        if self._ses is None:
            self._ses = _ses_client()
        kwargs = {
            'FromEmailAddress': message.from_email or settings.DEFAULT_FROM_EMAIL,
            'Destination': {'ToAddresses': list(message.to)},
            'Content': {'Raw': {'Data': message.message().as_bytes(linesep='\r\n')}},
        }
        if settings.SES_CONFIGURATION_SET:
            kwargs['ConfigurationSetName'] = settings.SES_CONFIGURATION_SET
        recipient = message.to[0] if message.to else ''
        task_id = getattr(message, 'notification_id', None)
        try:
            response = self._ses.send_email(**kwargs)
        except Exception as exc:
            EmailDelivery.objects.create(recipient=recipient, subject=(message.subject or '')[:300],
                                         notification_id=task_id, status=EmailDelivery.Status.FAILED,
                                         detail=str(exc)[:2000])
            raise
        message_id = response.get('MessageId', '') if isinstance(response, dict) else ''
        EmailDelivery.objects.create(message_id=message_id, recipient=recipient,
                                     subject=(message.subject or '')[:300], notification_id=task_id)

    def send_messages(self, email_messages):
        sent = 0
        to_mailbox = []
        for message in email_messages:
            if not message.reply_to and getattr(settings, 'EMAIL_REPLY_TO', ''):
                message.reply_to = [settings.EMAIL_REPLY_TO]
            recipients = message.recipients()
            real = [r for r in recipients if may_use_ses(r)]
            test = [r for r in recipients if r not in real]
            for r in real:
                try:
                    self._send_ses(_with_recipients(message, [r]))
                    sent += 1
                except Exception:
                    logger.exception('SES send failed (subject=%r)', message.subject)
                    if not self.fail_silently:
                        raise
            if test:
                to_mailbox.append(_with_recipients(message, test))
        if to_mailbox:
            if self._mailbox is None:
                logger.info('No test mailbox configured: %d message(s) not sent', len(to_mailbox))
            else:
                sent += self._mailbox.send_messages(to_mailbox) or 0
        return sent
