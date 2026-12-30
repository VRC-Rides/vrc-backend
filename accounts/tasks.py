from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail

from notifications.html_email import FOOTER_ACCOUNT, build_html


@shared_task(bind=True, max_retries=200)
def send_account_email(self, to: str, subject: str, body: str) -> None:
    """Password changed and account deleted (see accounts/emails.py): sent directly, never stored. The daily
    limit or a temporary error retries every 15 minutes for two days; only a refused address gives up."""
    from notifications.queue import classify, paused_until

    try:
        if paused_until():
            from notifications.queue import EmailLimitReached

            raise EmailLimitReached()
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False,
                  html_message=build_html(subject, body, footer_reason=FOOTER_ACCOUNT))
    except Exception as exc:  # noqa: BLE001
        if classify(exc) == 'permanent' or self.request.retries >= 192:
            raise
        raise self.retry(exc=exc, countdown=900)


@shared_task
def send_password_reset_for(email: str) -> bool:
    """Forgot password: every request enqueues this with the typed address, known or not, so the
    request itself does the same work either way. The account lookup and the per-address limit
    happen here."""
    from django.contrib.auth import get_user_model

    from notifications.services import queue_email

    from .password_views import email_quota_ok

    user = get_user_model().objects.filter(email__iexact=email, is_active=True, deleted_at__isnull=True).first()
    if user is None or not user.has_usable_password() or not email_quota_ok(email):
        return False
    # Urgent in the email queue; the link is made when the email is really sent (accounts.emails.account_parts).
    return queue_email(user, 'password_reset', user.email, now=True) is not None
