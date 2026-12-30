"""
Transactional notification dispatch.

Call `notify(user, event, context)` from anywhere in the codebase. It records a
NotificationTask and hands delivery to a Celery task. Delivery failures are
isolated, they never break the request that triggered them.
"""

import contextvars
import logging
from contextlib import contextmanager

from django.db import transaction

from .models import NotificationTask

logger = logging.getLogger(__name__)

_muted = contextvars.ContextVar('notifications_muted', default=False)


@contextmanager
def muted():
    """No emails or pushes inside this block (used by seed commands, so seeding never mails anyone)."""
    token = _muted.set(True)
    try:
        yield
    finally:
        _muted.reset(token)


def notify(*, user, event: str, context: dict | None = None) -> NotificationTask | None:
    """
    Queue an email notification for `user` about `event`.

    Returns the NotificationTask, or None if the user has no email or queuing
    fails (we never raise, notifications are best-effort side effects).
    """
    if _muted.get():
        return None
    to_email = getattr(user, "contact_email", None) or getattr(user, "email", None) if user is not None else None
    if user is None or not to_email:
        return None

    ctx = dict(context or {})
    # Always provide the recipient's first name for greetings.
    ctx.setdefault("first_name", getattr(user, "first_name", "") or "")

    task = queue_email(user, event, to_email, ctx)
    if task is None:
        return None
    try:
        from .push import queue_push

        queue_push(user, event, ctx)
    except Exception:  # noqa: BLE001 - push is best effort
        logger.exception("Failed to queue push for event=%s", event)
    return task


def queue_email(user, event: str, to_email: str, ctx: dict | None = None, *, now: bool = False) -> NotificationTask | None:
    """Record one email in the queue and send it after the surrounding transaction commits (a rolled-back
    change never produces an email). A send stopped by the daily limit stays queued (notifications/queue.py)."""
    from .queue import URGENT_EVENTS

    try:
        task = NotificationTask.objects.create(
            user=user,
            channel=NotificationTask.Channel.EMAIL,
            subject=event,  # human subject is rendered at delivery time
            payload={"event": event, "context": dict(ctx or {}), "to": to_email},
            status=NotificationTask.Status.QUEUED,
            priority=NotificationTask.Priority.URGENT if event in URGENT_EVENTS else NotificationTask.Priority.NORMAL,
        )
    except Exception:  # noqa: BLE001 - never let notification bookkeeping break the caller
        logger.exception("Failed to create NotificationTask for event=%s", event)
        return None

    # Import here to avoid a circular import at module load (tasks imports services).
    from .tasks import deliver_notification

    def _enqueue():
        try:
            deliver_notification.delay(task.id)
        except Exception:  # noqa: BLE001 - broker down etc.; the row stays QUEUED for send_waiting_emails
            logger.exception("Failed to enqueue delivery for NotificationTask id=%s", task.id)

    if now:  # already after the commit (a Celery task or an on_commit callback)
        _enqueue()
    else:
        transaction.on_commit(_enqueue)
    return task


def admin_path(subject: str, metadata: dict) -> str:
    """The page where an admin acts on the alert: the item itself, not the admin home page."""
    booking_id = metadata.get("booking_id")
    lowered = subject.lower()
    if booking_id and "insurance" in lowered:
        return f"/admin/approvals?tab=insurance&booking={booking_id}"
    if booking_id and "document" in lowered:
        return f"/admin/approvals?tab=licenses&booking={booking_id}"
    if booking_id and "damage claim" in lowered:
        return f"/admin/claims?booking={booking_id}"
    if "dispute" in lowered:
        return "/admin/disputes"
    if "refund" in lowered:
        return "/admin/refunds"
    if "report" in lowered:
        return "/admin/reports"
    if booking_id:
        return f"/admin/bookings?booking={booking_id}"
    return "/admin"


def alert_admins(*, subject: str, body: str, metadata: dict | None = None) -> None:
    """Email every admin (and ADMIN_ALERT_EMAILS) and keep an audit record."""
    if _muted.get():
        return
    import re

    from django.conf import settings
    from django.core.mail import send_mail

    body = re.sub(r'(?<!\.)\.\.(?!\.)', '.', body)  # parts joined with ". " never end in ".."

    from accounts.models import User
    from adminops.models import AuditLog

    alert = None
    try:
        alert = AuditLog.objects.create(actor=None, action=f"alert: {subject}"[:200],
                                        metadata={"body": body, **(metadata or {})})
    except Exception:  # noqa: BLE001
        logger.exception("Failed to write admin alert audit log")
    context = {"subject": subject, "body": body, "admin_path": admin_path(subject, metadata or {})}
    if alert is not None:
        context["alert_id"] = alert.id  # a delayed alert email is not sent once the alert is closed
    if (metadata or {}).get("booking_id"):
        context["booking_id"] = metadata["booking_id"]
    for admin in User.objects.filter(role=User.Role.ADMIN, is_active=True):
        notify(user=admin, event="admin_alert", context=context)
    extra = getattr(settings, "ADMIN_ALERT_EMAILS", [])
    if extra:
        def _send():
            try:
                from .html_email import build_html

                title = f"[VRC Rides alert] {subject}"
                send_mail(title, body, settings.DEFAULT_FROM_EMAIL, extra, fail_silently=True,
                          html_message=build_html(title, body, footer_reason="You are receiving this admin alert because your address is on the admin alert list."))
            except Exception:  # noqa: BLE001
                logger.exception("Failed to send admin alert email")

        transaction.on_commit(_send)
