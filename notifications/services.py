"""
Transactional notification dispatch.

Call `notify(user, event, context)` from anywhere in the codebase. It records a
NotificationTask and hands delivery to a Celery task. Delivery failures are
isolated — they never break the request that triggered them.
"""

import logging

from .models import NotificationTask

logger = logging.getLogger(__name__)


def notify(*, user, event: str, context: dict | None = None) -> NotificationTask | None:
    """
    Queue an email notification for `user` about `event`.

    Returns the NotificationTask, or None if the user has no email or queuing
    fails (we never raise — notifications are best-effort side effects).
    """
    if user is None or not getattr(user, "email", None):
        return None

    ctx = dict(context or {})
    # Always provide the recipient's first name for greetings.
    ctx.setdefault("first_name", getattr(user, "first_name", "") or "")

    try:
        task = NotificationTask.objects.create(
            user=user,
            channel=NotificationTask.Channel.EMAIL,
            subject=event,  # human subject is rendered at delivery time
            payload={"event": event, "context": ctx, "to": user.email},
            status=NotificationTask.Status.QUEUED,
        )
    except Exception:  # noqa: BLE001 - never let notification bookkeeping break the caller
        logger.exception("Failed to create NotificationTask for event=%s", event)
        return None

    # Import here to avoid a circular import at module load (tasks imports services).
    from .tasks import deliver_notification

    try:
        deliver_notification.delay(task.id)
    except Exception:  # noqa: BLE001 - broker down etc.; task row remains QUEUED for retry/inspection
        logger.exception("Failed to enqueue delivery for NotificationTask id=%s", task.id)
    return task
