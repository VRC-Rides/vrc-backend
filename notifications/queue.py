"""The email queue: a real email is never lost to the daily sending limit or a temporary error.

- Every email is a NotificationTask. `send_task` claims it (QUEUED -> SENDING) so two workers never send it twice,
  checks it is still true, and sends it.
- The daily limit or a temporary error puts it back to QUEUED with a later next_attempt_at; while the limit lasts,
  all sending pauses (one shared mark), and admins get ONE alert in plain words, not one per email.
- Only a permanent error (the address was refused) marks it FAILED.
- `send_waiting` (Celery Beat) sends what is due: urgent first (password reset, email confirmation, guest trip
  link), then the oldest. Sample emails use only what is left of the daily limit (see `room_for_samples`).
- Before a delayed email goes out it is checked again: "pay now" for a booking no longer waiting for payment,
  "trip starts soon" after pickup, an older copy of a link that was sent again, are not sent (SKIPPED).
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

URGENT_EVENTS = frozenset({'password_reset', 'verify_email', 'guest_trip_link'})
# Account emails whose link is made at sending (never stored): see accounts/emails.py.
ACCOUNT_EVENTS = frozenset({'password_reset', 'verify_email'})

PAUSE_KEY = 'email-queue:paused-until'
SIMULATE_KEY = 'email-queue:simulate-limit'
LIMIT_ALERT = 'Emails are waiting: daily sending limit reached'
GIVE_UP_AFTER = timedelta(days=7)  # a temporary error that lasts a week: the email is no longer useful
STUCK_AFTER = timedelta(minutes=10)  # a worker that died while sending


class EmailLimitReached(Exception):
    """Raised instead of sending while the (simulated) daily limit is used up."""

    def __init__(self, message='Daily message quota exceeded (simulated on the QA site).'):
        super().__init__(message)


# ---------------------------------------------------------------- errors

LIMIT_CODES = {'TooManyRequestsException', 'LimitExceededException', 'Throttling', 'ThrottlingException',
               'MaxSendingRateExceeded', 'SendingPausedException'}
# Only a refused address is permanent; setup problems (a missing configuration set) wait like any other error.
PERMANENT_CODES = {'MessageRejected'}


def _code(exc) -> str:
    response = getattr(exc, 'response', None)
    if isinstance(response, dict):
        return str((response.get('Error') or {}).get('Code') or '')
    return ''


def classify(exc) -> str:
    """'limit' (daily or per-second limit), 'permanent' (the address was refused) or 'temporary' (anything else)."""
    if isinstance(exc, EmailLimitReached):
        return 'limit'
    code, text = _code(exc), str(exc).lower()
    if code in LIMIT_CODES or 'quota' in text or 'rate exceeded' in text or 'toomanyrequests' in text:
        return 'limit'
    import smtplib

    if code in PERMANENT_CODES or isinstance(exc, smtplib.SMTPRecipientsRefused):
        return 'permanent'
    return 'temporary'


def plain_error(kind: str) -> str:
    return {'limit': 'Waiting: the daily sending limit was reached.',
            'permanent': 'The address was refused, so this email cannot be delivered.',
            'temporary': 'Waiting: the mail service did not answer; trying again.'}[kind]


# ---------------------------------------------------------------- pause and simulation

def paused_until():
    value = cache.get(PAUSE_KEY)
    return value if value and value > timezone.now() else None


def pause(minutes: int | None = None) -> None:
    minutes = minutes or int(getattr(settings, 'EMAIL_LIMIT_RETRY_MINUTES', 15))
    cache.set(PAUSE_KEY, timezone.now() + timedelta(minutes=minutes), minutes * 60)


def resume() -> None:
    cache.delete(PAUSE_KEY)


def simulating_limit() -> bool:
    return bool(cache.get(SIMULATE_KEY))


def simulate_limit(on: bool) -> None:
    """QA only: make every send act as if the daily limit were used up (management command email_limit)."""
    if on:
        cache.set(SIMULATE_KEY, True, 48 * 3600)
    else:
        cache.delete(SIMULATE_KEY)
        resume()


def _backoff(attempts: int) -> timedelta:
    return timedelta(minutes=min(60, 2 ** min(attempts, 6)))


# ---------------------------------------------------------------- still true?

def _booking(ctx):
    from bookings.models import Booking

    if not ctx.get('booking_id'):
        return None, False
    return Booking.objects.filter(pk=ctx['booking_id']).select_related('vehicle').first(), True


_ENDED = {'cancelled', 'expired', 'declined'}
# Emails that are still true after a booking was canceled, declined or expired.
_AFTER_END = {'booking_cancelled', 'owner_booking_cancelled', 'booking_declined', 'booking_expired',
              'booking_hold_expired', 'owner_booking_expired', 'refund_issued', 'deposit_released',
              'admin_alert', 'new_message', 'review_received', 'guest_keep_trip'}
_NEEDS_STATUS = {
    'booking_created': {'awaiting_payment'}, 'booking_accepted': {'awaiting_payment'},
    'payment_failed': {'awaiting_payment'},
    'booking_held': {'held'}, 'booking_owner_approved': {'held'}, 'owner_booking_held': {'held'},
    'owner_booking_request': {'held', 'requested'}, 'booking_requested': {'requested'},
    'trip_reminder': {'confirmed'}, 'owner_trip_reminder': {'confirmed'}, 'pickup_reminder': {'confirmed'},
    'return_reminder': {'confirmed', 'in_progress'},
}
_BEFORE_START = {'trip_reminder', 'owner_trip_reminder', 'pickup_reminder'}


def still_true(task) -> tuple[bool, str]:
    """(True, '') when the email can still be sent as it is; else (False, why)."""
    payload = task.payload or {}
    event, ctx = payload.get('event') or '', payload.get('context') or {}
    now = timezone.now()
    if timezone.now() - task.created_at > GIVE_UP_AFTER:
        return False, 'Not sent within 7 days.'
    if event in URGENT_EVENTS:
        # Only the newest copy goes out: an older link would no longer work.
        from .models import NotificationTask

        newer = NotificationTask.objects.filter(user_id=task.user_id, payload__event=event, id__gt=task.id)
        if event == 'guest_trip_link' and ctx.get('booking_id'):
            newer = newer.filter(payload__context__booking_id=ctx['booking_id'])
        if newer.exclude(status__in=('skipped', 'failed')).exists():
            return False, 'A newer copy of this email was asked for.'
        if event == 'verify_email' and getattr(task.user, 'email_verified_at', None):
            return False, 'The email address is already confirmed.'
    if event in ACCOUNT_EVENTS:
        user = task.user
        if (payload.get('to') or '').strip().lower() != (user.email or '').strip().lower():
            return False, 'The account address changed since this email was asked for.'
        if not user.is_active or getattr(user, 'deleted_at', None):
            return False, 'The account is no longer active.'
        if event == 'password_reset' and not user.has_usable_password():
            return False, 'The account has no password to reset.'
    booking, has_booking = _booking(ctx)
    if has_booking:
        if booking is None:
            return False, 'The booking no longer exists.'
        if booking.status in _ENDED and event not in _AFTER_END and event not in URGENT_EVENTS:
            return False, f'The booking is {booking.get_status_display().lower()}.'
        wanted = _NEEDS_STATUS.get(event)
        if wanted and booking.status not in wanted:
            return False, f'The booking is now {booking.get_status_display().lower()}.'
        if event in _BEFORE_START and booking.start_at <= now:
            return False, 'The trip has already started.'
        if event == 'return_reminder' and booking.end_at <= now:
            return False, 'The return time has passed.'
    if ctx.get('offer_id') and event in ('offer_received', 'offer_countered'):
        from marketplace.models import Offer

        offer = Offer.objects.filter(pk=ctx['offer_id']).first()
        if offer is None or offer.status not in ('pending', 'countered') or offer.expires_at <= now:
            return False, 'The offer is no longer waiting for an answer.'
    if event == 'damage_claim_reminder' and ctx.get('claim_id'):
        from trips.models import DamageClaim

        if not DamageClaim.objects.filter(pk=ctx['claim_id'], status='open').exists():
            return False, 'The damage claim was already decided.'
    if event == 'admin_alert' and ctx.get('alert_id'):
        from adminops.models import AlertState

        if AlertState.objects.filter(alert_id=ctx['alert_id'], done_at__isnull=False).exists():
            return False, 'The alert was already closed.'
    return True, ''


# ---------------------------------------------------------------- sending

def _claim(task_id: int, *, due_only: bool):
    from .models import EmailDelivery, NotificationTask

    now = timezone.now()
    with transaction.atomic():
        task = (NotificationTask.objects.select_for_update(skip_locked=True)
                .filter(pk=task_id, status=NotificationTask.Status.QUEUED).first())
        if task is None:
            return None
        if due_only and task.next_attempt_at and task.next_attempt_at > now:
            return None
        # Already handed to SES once (a worker died before marking it): never a second copy.
        if EmailDelivery.objects.filter(notification_id=task.pk).exclude(status=EmailDelivery.Status.FAILED).exists():
            task.status, task.sent_at = NotificationTask.Status.SENT, task.sent_at or now
            task.save(update_fields=['status', 'sent_at'])
            return None
        task.status = NotificationTask.Status.SENDING
        task.attempts += 1
        task.next_attempt_at = now
        task.save(update_fields=['status', 'attempts', 'next_attempt_at'])
        return task


def send_task(task_id: int, *, due_only: bool = False) -> str:
    """Send one queued email. Returns 'sent', 'skipped', 'waiting', 'failed' or '' (nothing to do)."""
    from .models import NotificationTask

    if paused_until():
        NotificationTask.objects.filter(pk=task_id, status=NotificationTask.Status.QUEUED,
                                        next_attempt_at__isnull=True).update(next_attempt_at=paused_until(),
                                                                             last_error=plain_error('limit'))
        return 'waiting'
    task = _claim(task_id, due_only=due_only)
    if task is None:
        return ''
    payload = task.payload or {}
    if not payload.get('event') or not payload.get('to'):
        _finish(task, NotificationTask.Status.FAILED, 'Nothing to send: no event or address.')
        return 'failed'
    ok, why = still_true(task)
    if not ok:
        _finish(task, NotificationTask.Status.SKIPPED, why)
        return 'skipped'
    try:
        subject = _send(task)
    except Exception as exc:  # noqa: BLE001 - every error is sorted below; none loses the email
        kind = classify(exc)
        logger.warning('Email %s (%s) not sent: %s', task.pk, payload.get('event'), kind)
        if kind == 'permanent':
            _finish(task, NotificationTask.Status.FAILED, plain_error(kind))
            _alert_refused(task)
            return 'failed'
        later = timezone.now() + _backoff(task.attempts)
        if kind == 'limit':
            pause()
            later = paused_until() or later
        task.status, task.next_attempt_at, task.last_error = NotificationTask.Status.QUEUED, later, plain_error(kind)
        task.save(update_fields=['status', 'next_attempt_at', 'last_error'])
        if kind == 'limit':
            limit_alert()
        return 'waiting'
    task.status, task.sent_at, task.last_error = NotificationTask.Status.SENT, timezone.now(), ''
    task.payload = {**payload, 'subject': subject, 'sent_at': task.sent_at.isoformat()}
    task.save(update_fields=['status', 'sent_at', 'last_error', 'payload'])
    return 'sent'


def _finish(task, status, why: str) -> None:
    task.status, task.last_error = status, why[:300]
    task.save(update_fields=['status', 'last_error'])


def _send(task) -> str:
    from django.core.mail import EmailMultiAlternatives

    from .compose import compose_parts
    from .tasks import _guest_links

    payload = task.payload or {}
    event, ctx = payload['event'], payload.get('context', {})
    if simulating_limit() and getattr(settings, 'ENVIRONMENT', '') in ('staging', 'development'):
        raise EmailLimitReached()  # QA check of the email queue (management command email_limit)
    if event in ACCOUNT_EVENTS:
        from accounts.emails import account_parts

        parts = account_parts(task.user, event)
    else:
        parts = compose_parts(event, ctx, user=task.user, link_fix=lambda text: _guest_links(task, ctx, text))
    message = EmailMultiAlternatives(parts['subject'], parts['text'], settings.DEFAULT_FROM_EMAIL, [payload['to']],
                                     headers=parts.get('headers') or {})
    message.attach_alternative(parts['html'], 'text/html')
    message.notification_id = task.id  # links the SES delivery record to this notification
    message.send(fail_silently=False)
    return parts['subject']


def waiting_queryset():
    from .models import NotificationTask

    return NotificationTask.objects.filter(channel=NotificationTask.Channel.EMAIL,
                                           status=NotificationTask.Status.QUEUED)


def send_waiting(limit: int = 200) -> dict:
    """Celery Beat: send every due email, urgent first, then the oldest. Stops at the daily limit."""
    from .models import NotificationTask

    now = timezone.now()
    # A worker that died in the middle of a send: back to the queue (the claim never sends a second copy).
    NotificationTask.objects.filter(status=NotificationTask.Status.SENDING,
                                    next_attempt_at__lt=now - STUCK_AFTER).update(status=NotificationTask.Status.QUEUED)
    counts = {'sent': 0, 'skipped': 0, 'waiting': 0, 'failed': 0}
    if paused_until():
        close_limit_alert_if_clear()
        return counts
    due = (waiting_queryset().filter(next_attempt_at__isnull=True) | waiting_queryset().filter(next_attempt_at__lte=now))
    for task_id in due.order_by('priority', 'created_at', 'id').values_list('id', flat=True)[:limit]:
        result = send_task(task_id, due_only=True)
        if result:
            counts[result] += 1
        if result == 'waiting' and paused_until():
            break
    close_limit_alert_if_clear()
    return counts


# ---------------------------------------------------------------- samples

def room_for_samples() -> int:
    """How many sample emails may go now: none while a real email waits, and always leaving room in the daily
    limit for real ones (EMAIL_SAMPLE_RESERVE, default a quarter of the limit, at least 25)."""
    if paused_until() or simulating_limit() or waiting_queryset().exists():
        return 0
    quota = ses_quota()
    if quota is None:
        return 10**6  # no SES (development, test mailbox): nothing to share
    max_24h, sent_24h = quota
    reserve = int(getattr(settings, 'EMAIL_SAMPLE_RESERVE', 0) or max(25, max_24h // 4))
    return max(0, int(max_24h - sent_24h - reserve))


def ses_quota():
    """(max per 24 hours, sent in the last 24 hours), or None when email does not go through SES. Read from SES
    when the server may (ses:GetAccount); otherwise from our own records: every email handed to SES is an
    EmailDelivery row, and the limit is SES_DAILY_LIMIT (the sandbox allows 200)."""
    if getattr(settings, 'EMAIL_BACKEND', '') != 'notifications.mail.RoutingEmailBackend':
        return None
    try:
        from .mail import _ses_client

        quota = _ses_client().get_account().get('SendQuota') or {}
        return float(quota.get('Max24HourSend', 0)), float(quota.get('SentLast24Hours', 0))
    except Exception:  # noqa: BLE001 - no permission or no answer: count our own sends
        return own_quota()


def own_quota():
    from .models import EmailDelivery

    since = timezone.now() - timedelta(hours=24)
    sent = EmailDelivery.objects.filter(created_at__gte=since).exclude(status=EmailDelivery.Status.FAILED).count()
    return float(getattr(settings, 'SES_DAILY_LIMIT', 200)), float(sent)


# ---------------------------------------------------------------- admin alerts

def _open_limit_alert():
    from adminops.alerts import alert_queryset

    return alert_queryset().filter(action=f'alert: {LIMIT_ALERT}').exclude(state__done_at__isnull=False).first()


def limit_alert() -> None:
    """One alert for the whole problem, while it lasts (never one per email)."""
    if _open_limit_alert() is not None or not cache.add('email-queue:limit-alert-lock', 1, 120):
        return  # one alert, even when two workers reach the limit at the same moment
    from .services import alert_admins

    count = waiting_queryset().count()
    alert_admins(subject=LIMIT_ALERT,
                 body=(f'Amazon\'s daily sending limit was reached, so {count} email{"s" if count != 1 else ""} '
                       'are waiting. They go out by themselves when sending is possible again, the most important '
                       'first (password resets, email confirmations and trip links), and each goes out once. This '
                       'alert closes by itself when the queue is empty.'),
                 metadata={'kind': 'email_limit'})


def close_limit_alert_if_clear() -> None:
    alert = _open_limit_alert()
    if alert is None or paused_until() or waiting_queryset().exists():
        return
    from adminops.alerts import close_by_itself

    close_by_itself(alert, 'Every waiting email was sent.')


def _alert_refused(task) -> None:
    if (task.payload or {}).get('event') == 'admin_alert':
        return  # never alert about an alert (no loop)
    from .services import alert_admins

    ctx = (task.payload or {}).get('context') or {}
    meta = {'notification_id': task.pk, 'event': task.payload.get('event')}
    where = ''
    if ctx.get('booking_id'):
        meta['booking_id'] = ctx['booking_id']
        where = f' (booking {ctx["booking_id"]})'
    alert_admins(subject='An email address was refused',
                 body=f'An email{where} could not be delivered because the address was refused. Ask the person to '
                      'check the email address on their account.', metadata=meta)
