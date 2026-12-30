"""Account emails that carry secrets (reset and verification links).

Password reset and email confirmation go through the email queue as urgent (notifications/queue.py), but the
queue row holds only which email it is, never the link: the link is made when the email is really sent, so a
reset delayed by the daily sending limit still works when it arrives. The other account emails (password
changed, account deleted) are sent by a Celery task. The request only enqueues, so the answer takes the same
time whether or not an email goes out.
"""

import logging

from django.conf import settings
from django.core import signing
from django.db import transaction

logger = logging.getLogger(__name__)

VERIFY_SALT = 'vrc.email-verify'


def _queue(to: str, subject: str, body: str) -> None:
    def _send():
        from .tasks import send_account_email

        try:
            send_account_email.delay(to, subject, body)
        except Exception:  # noqa: BLE001 - broker down: the user can ask again
            logger.exception('Could not queue an account email')

    transaction.on_commit(_send)


def _frontend(path: str) -> str:
    return f"{settings.FRONTEND_BASE_URL.rstrip('/')}{path}"


def password_reset_message(user, uid: str, token: str) -> tuple[str, str]:
    minutes = max(1, settings.PASSWORD_RESET_TIMEOUT // 60)
    link = _frontend(f'/reset-password?uid={uid}&token={token}')
    body = (
        f"Hi {user.first_name or 'there'},\n\n"
        f"Someone asked to reset the password for your VRC Rides account. To choose a new password, open:\n\n"
        f"{link}\n\n"
        f"The link works once and expires in {minutes} minutes. Choosing a new password signs you out on every device.\n\n"
        "If you did not ask for this, ignore this email; your password stays the same.\n\nVRC Rides"
    )
    return 'Reset your VRC Rides password', body


def password_changed_message(user) -> tuple[str, str]:
    body = (
        f"Hi {user.first_name or 'there'},\n\n"
        "The password for your VRC Rides account was just changed, and other devices were signed out.\n\n"
        "If this was not you, reset your password now and write to vrcrides@gmail.com so we can help.\n\n"
        f"{_frontend('/forgot-password')}\n\nVRC Rides"
    )
    return 'Your VRC Rides password was changed', body


def send_password_changed(user) -> None:
    _queue(user.email, *password_changed_message(user))


def verification_token(user) -> str:
    return signing.dumps({'u': str(user.pk), 'e': user.email.lower()}, salt=VERIFY_SALT)


def read_verification_token(token: str) -> dict | None:
    try:
        return signing.loads(token, salt=VERIFY_SALT, max_age=settings.EMAIL_VERIFY_MAX_AGE)
    except (signing.BadSignature, signing.SignatureExpired, TypeError, ValueError):
        return None


def verification_message(user) -> tuple[str, str]:
    link = _frontend(f'/verify-email?token={verification_token(user)}')
    days = max(1, settings.EMAIL_VERIFY_MAX_AGE // 86400)
    body = (
        f"Hi {user.first_name or 'there'},\n\n"
        "Confirm your email address to book, list cars, make offers and message on VRC Rides:\n\n"
        f"{link}\n\n"
        f"The link expires in {days} days. If you did not create an account, ignore this email.\n\nVRC Rides"
    )
    return 'Confirm your email for VRC Rides', body


def send_verification(user) -> None:
    def _send():
        from notifications.services import queue_email

        queue_email(user, 'verify_email', user.email, now=True)

    transaction.on_commit(_send)


def account_parts(user, event: str) -> dict:
    """The reset or confirmation email for the queue, with a link made now (never stored)."""
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    from notifications.html_email import FOOTER_ACCOUNT, build_html

    if event == 'password_reset':
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        subject, body = password_reset_message(user, uid, default_token_generator.make_token(user))
    elif event == 'verify_email':
        subject, body = verification_message(user)
    else:  # pragma: no cover - only the two urgent account emails come here
        raise ValueError(event)
    return {'subject': subject, 'text': body, 'html': build_html(subject, body, footer_reason=FOOTER_ACCOUNT),
            'headers': {}}


def account_deleted_message(first_name: str = '') -> tuple[str, str]:
    body = (
        f"Hi {first_name or 'there'},\n\n"
        "Your VRC Rides account was deleted, and your personal data was removed. Records we must keep, such as payment "
        "records, stay without your name and contact details.\n\n"
        "If you did not do this, write to vrcrides@gmail.com right away.\n\nVRC Rides"
    )
    return 'Your VRC Rides account was deleted', body


def send_account_deleted(to: str, first_name: str = '') -> None:
    """Goes to the address the account had, read before deletion (the account itself no longer has it)."""
    _queue(to, *account_deleted_message(first_name))
