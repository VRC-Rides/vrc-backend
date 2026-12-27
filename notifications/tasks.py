import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .emails import render
from .html_email import build_html
from .models import NotificationTask

logger = logging.getLogger(__name__)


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
        subject, body = render(event, ctx)
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[to_email],
            fail_silently=False,
            html_message=build_html(subject, body),
        )
    except Exception:
        task.status = NotificationTask.Status.FAILED
        task.save(update_fields=["status"])
        logger.exception("Failed to deliver notification id=%s event=%s", task_id, event)
        raise  # let Celery autoretry

    task.status = NotificationTask.Status.SENT
    task.payload = {**payload, "subject": subject, "sent_at": timezone.now().isoformat()}
    task.save(update_fields=["status", "payload"])
