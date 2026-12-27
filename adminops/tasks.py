from celery import shared_task


@shared_task
def purge_expired_private_files() -> dict:
    """Daily retention sweep; does nothing unless PRIVATE_FILE_RETENTION_DAYS > 0."""
    from vrcrides.retention import purge_expired_private_files as run

    return run()


@shared_task(autoretry_for=(Exception,), retry_backoff=True, retry_kwargs={'max_retries': 3})
def send_contact_message(message_id: int) -> None:
    """Forward a contact-form message to the support inbox, replying straight to the sender."""
    from django.conf import settings
    from django.core.mail import EmailMessage

    from .models import ContactMessage

    to = (getattr(settings, 'SUPPORT_EMAIL', '') or '').strip()
    if not to:
        return
    msg = ContactMessage.objects.filter(pk=message_id).first()
    if msg is None:
        return
    body = (
        f'From: {msg.name} <{msg.email}>\n'
        f'Topic: {msg.get_topic_display()}\n'
        f'Logged in: {"yes, user " + str(msg.user_id) if msg.user_id else "no"}\n\n'
        f'{msg.message}\n'
    )
    EmailMessage(
        subject=f'[VRC Rides contact] {msg.get_topic_display()}',
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to],
        reply_to=[msg.email],
    ).send(fail_silently=False)
