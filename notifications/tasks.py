import logging

from celery import shared_task
from django.conf import settings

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


@shared_task
def deliver_notification(task_id: int) -> str:
    """Send one queued email now (notifications/queue.py). The daily limit or a temporary error keeps it queued
    for send_waiting_emails; it is never retried into a permanent failure."""
    from .queue import send_task

    return send_task(task_id)


@shared_task
def send_waiting_emails() -> dict:
    """Celery Beat: send every email that is due, urgent first."""
    from .queue import send_waiting

    return send_waiting()
