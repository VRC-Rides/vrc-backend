from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail

from notifications.html_email import FOOTER_ACCOUNT, build_html


@shared_task(bind=True, autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={'max_retries': 3})
def send_account_email(self, to: str, subject: str, body: str) -> None:
    """Reset/verification emails (see accounts/emails.py): sent directly, never stored."""
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False,
              html_message=build_html(subject, body, footer_reason=FOOTER_ACCOUNT))


@shared_task
def send_password_reset_for(email: str) -> bool:
    """Forgot password: every request enqueues this with the typed address, known or not, so the
    request itself does the same work either way. The account lookup and the per-address limit
    happen here."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    from .emails import password_reset_message
    from .password_views import email_quota_ok

    user = get_user_model().objects.filter(email__iexact=email, is_active=True, deleted_at__isnull=True).first()
    if user is None or not user.has_usable_password() or not email_quota_ok(email):
        return False
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    subject, body = password_reset_message(user, uid, default_token_generator.make_token(user))
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False,
              html_message=build_html(subject, body, footer_reason=FOOTER_ACCOUNT))
    return True
