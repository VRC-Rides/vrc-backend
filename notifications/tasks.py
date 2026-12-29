import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from .compose import compose_parts
from .models import NotificationTask

logger = logging.getLogger(__name__)


def _guest_links(task, ctx: dict, body: str) -> str:
    """A guest has no account pages: every link in their email opens their private trip link instead. The link
    is made now, at sending, and never stored in the notification row."""
    user = task.user
    if not (user and user.is_guest and ctx.get("booking_id")):
        return body
    import re

    from bookings.guest import issue_link
    from bookings.models import Booking

    booking = Booking.objects.filter(pk=ctx["booking_id"], user=user).first()
    if booking is None:
        return body
    token = issue_link(booking, proven=True)
    base = getattr(settings, "FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")
    trip_url = f"{base}/trip/{token}"
    return re.sub(re.escape(base) + r"/(dashboard|booking)[^\s]*", trip_url, body)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def deliver_notification(self, task_id: int) -> None:
    """Render and send a queued NotificationTask. Idempotent on SENT."""
    try:
        task = NotificationTask.objects.get(id=task_id)
    except NotificationTask.DoesNotExist:
        return

    if task.status == NotificationTask.Status.SENT:
        return

    payload = task.payload or {}
    event = payload.get("event")
    ctx = payload.get("context", {})
    to_email = payload.get("to")

    if not event or not to_email:
        task.status = NotificationTask.Status.FAILED
        task.save(update_fields=["status"])
        return

    try:
        parts = compose_parts(event, ctx, user=task.user, link_fix=lambda text: _guest_links(task, ctx, text))
        subject = parts['subject']
        message = EmailMultiAlternatives(subject, parts['text'], settings.DEFAULT_FROM_EMAIL, [to_email],
                                         headers=parts['headers'])
        message.attach_alternative(parts['html'], 'text/html')
        message.notification_id = task.id  # links the SES delivery record to this notification
        message.send(fail_silently=False)
    except Exception as exc:
        task.status = NotificationTask.Status.FAILED
        task.save(update_fields=["status"])
        logger.exception("Failed to deliver notification id=%s event=%s", task_id, event)
        # Never alert about an alert that could not be sent (no loop).
        if self.request.retries >= (self.max_retries or 0) and event != 'admin_alert':
            from .services import alert_admins

            alert_admins(subject='An email could not be sent',
                         body=f'Email "{event}" (notification {task_id}) failed after {self.request.retries + 1} '
                              f'tries: {str(exc)[:300]}', metadata={'notification_id': task_id, 'event': event})
        raise  # let Celery autoretry

    task.status = NotificationTask.Status.SENT
    task.payload = {**payload, "subject": subject, "sent_at": timezone.now().isoformat()}
    task.save(update_fields=["status", "payload"])
