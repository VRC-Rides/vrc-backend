"""The admin alert list: AuditLog rows whose action starts with "alert: ", with read and done marks."""

from django.db import transaction
from django.utils import timezone

from .models import AlertState, AuditLog

PREFIX = 'alert: '


def alert_queryset():
    return AuditLog.objects.filter(actor__isnull=True, action__startswith=PREFIX)


def open_count() -> int:
    """Alerts nobody has marked done: the number in the top bar and the length of the list's open view."""
    return alert_queryset().exclude(state__done_at__isnull=False).count()


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def alert_link(alert: AuditLog) -> dict | None:
    """The item the alert is about: label and page, or None when the alert names nothing."""
    from bookings.models import Booking
    from payments.models import Payment, Refund
    from notifications.services import admin_path

    meta = alert.metadata if isinstance(alert.metadata, dict) else {}
    subject = alert.action[len(PREFIX):]
    claim_id, booking_id = _int(meta.get('claim_id')), _int(meta.get('booking_id'))
    if claim_id:
        return {'label': f'Damage claim {claim_id}', 'href': f'/admin/claims/{claim_id}'}
    payment_id, refund_id = _int(meta.get('payment_id')), _int(meta.get('refund_id'))
    if not booking_id and payment_id:
        booking_id = Payment.objects.filter(pk=payment_id).values_list('booking_id', flat=True).first()
    if not booking_id and refund_id:
        booking_id = Refund.objects.filter(pk=refund_id).values_list('payment__booking_id', flat=True).first()
    if booking_id and Booking.objects.filter(pk=booking_id).exists():
        return {'label': f'Booking {booking_id}', 'href': f'/admin/bookings/{booking_id}'}
    user_id = meta.get('user_id') or meta.get('person_id')
    if user_id:
        return {'label': 'Person', 'href': f'/admin/people/{user_id}'}
    path = admin_path(subject, meta)
    if path and path != '/admin':
        return {'label': 'Open', 'href': path}
    return None


def alert_row(alert: AuditLog) -> dict:
    state = getattr(alert, 'state', None) if hasattr(alert, 'state') else None
    meta = alert.metadata if isinstance(alert.metadata, dict) else {}
    return {'id': alert.id, 'what': alert.action[len(PREFIX):], 'body': str(meta.get('body') or ''),
            'when': alert.created_at, 'link': alert_link(alert), 'read': bool(state and (state.read_at or state.done_at)),
            'done': bool(state and state.done_at)}


def mark(alert: AuditLog, verb: str, admin) -> None:
    now = timezone.now()
    with transaction.atomic():
        state, _ = AlertState.objects.select_for_update().get_or_create(alert=alert)
        if verb == 'read':
            state.read_at = state.read_at or now
        elif verb == 'done':
            state.read_at = state.read_at or now
            state.done_at = state.done_at or now
            state.done_by = state.done_by or admin
        elif verb == 'reopen':
            state.done_at, state.done_by = None, None
        state.save()
