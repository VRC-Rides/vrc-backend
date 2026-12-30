"""The admin alert list: AuditLog rows whose action starts with "alert: ", with read and done marks."""

from django.db import transaction
from django.utils import timezone

from .models import AlertState, AuditLog

PREFIX = 'alert: '


def alert_queryset():
    return AuditLog.objects.filter(actor__isnull=True, action__startswith=PREFIX)


def open_count() -> int:
    """Alerts that still need a person: the number in the top bar and the length of the list's open view.
    Alerts whose item is finished or gone are closed first (close_finished)."""
    close_finished()
    return alert_queryset().exclude(state__done_at__isnull=False).count()


def _get(model, pk):
    return model.objects.filter(pk=pk).first() if pk else None


def resolution(alert: AuditLog) -> str:
    """Why this alert no longer needs a person ('' while it still does). An alert closes by itself when its item
    is finished (claim decided, money sent, proof reviewed, report resolved, email sent) or no longer exists."""
    from bookings.models import Booking
    from notifications.models import NotificationTask
    from payments.models import ClaimTransfer, Payment, Refund
    from trips.models import DamageClaim

    meta = alert.metadata if isinstance(alert.metadata, dict) else {}
    subject = alert.action[len(PREFIX):].lower()
    gone = 'GONE:'
    if meta.get('kind') == 'email_limit':
        from notifications.queue import paused_until, waiting_queryset

        return '' if paused_until() or waiting_queryset().exists() else 'Every waiting email was sent.'
    if meta.get('kind') == 'email_stopped':
        from accounts.models import User

        user = User.objects.filter(pk=meta.get('user_id')).first()
        if user is None:
            return gone + 'The account no longer exists.'
        return '' if user.email_suppressed else 'The address was changed; emails go out again.'
    if meta.get('notification_id'):
        if 'did not arrive' in subject or 'refused' in subject:
            return ''  # the email was sent but bounced, or the address was refused: a person checks the address
        task = _get(NotificationTask, _int(meta['notification_id']))
        if task is None:
            return gone + 'The email no longer exists.'
        if task.status == 'sent':
            return 'The email was sent.'
        if task.status == 'skipped':
            return 'The email was no longer needed.'
        return ''
    if meta.get('claim_id'):
        claim = _get(DamageClaim, _int(meta['claim_id']))
        if claim is None:
            return gone + 'The damage claim no longer exists.'
        if 'money' in subject:
            transfer = ClaimTransfer.objects.filter(claim=claim).first()
            if transfer is not None and transfer.status == 'sent':
                return 'The claim money was sent to the owner.'
            if claim.status in ('open', 'rejected'):
                return 'No claim money is due.'
            return ''
        return 'The damage claim was decided.' if claim.status != 'open' else ''
    if meta.get('booking_insurance_id'):
        from insurance.models import BookingInsurance

        proof = _get(BookingInsurance, _int(meta['booking_insurance_id']))
        if proof is None:
            return gone + 'The insurance proof no longer exists.'
        return 'The insurance proof was reviewed.' if proof.status != 'submitted' else ''
    if meta.get('report_id'):
        from messaging.models import Report

        report = _get(Report, _int(meta['report_id']))
        if report is None:
            return gone + 'The report no longer exists.'
        return 'The report was dealt with.' if report.status != 'open' else ''
    if meta.get('refund_id'):
        refund = _get(Refund, _int(meta['refund_id']))
        if refund is None:
            return gone + 'The refund no longer exists.'
        return 'The refund went through.' if refund.status in ('succeeded', 'replaced') else ''
    if meta.get('payment_id'):
        payment = _get(Payment, _int(meta['payment_id']))
        if payment is None:
            return gone + 'The payment no longer exists.'
        if 'disput' in subject and 'closed' not in subject:
            return 'The dispute is closed.' if payment.dispute_status != 'open' else ''
        if 'payout' in subject and 'fail' in subject:
            return 'The payout was sent.' if payment.payout_status == 'paid' else ''
        if 'charge' in subject:
            return 'The card was charged.' if payment.status == 'succeeded' else ''
        return ''
    if meta.get('booking_id'):
        booking = _get(Booking, _int(meta['booking_id']))
        if booking is None:
            return gone + 'The booking no longer exists.'
        if 'documents to review' in subject and booking.status != 'held':
            return 'The booking no longer waits for a review.'
    return ''


def close_by_itself(alert: AuditLog, why: str) -> None:
    now = timezone.now()
    gone = why.startswith('GONE:')
    with transaction.atomic():
        state, _ = AlertState.objects.select_for_update().get_or_create(alert=alert)
        if state.done_at:
            return
        state.done_at, state.closed_note, state.item_gone = now, why.removeprefix('GONE:'), gone
        state.save()


def close_finished() -> int:
    """Close every open alert whose item is finished or gone. Returns how many were closed."""
    closed = 0
    for alert in alert_queryset().exclude(state__done_at__isnull=False):
        try:
            why = resolution(alert)
            if why:
                close_by_itself(alert, why)
                closed += 1
        except Exception:  # noqa: BLE001 - one odd alert must never break the list or the count
            continue
    return closed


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
        from trips.models import DamageClaim

        if not DamageClaim.objects.filter(pk=claim_id).exists():
            return None
        return {'label': f'Damage claim {claim_id}', 'href': f'/admin/claims/{claim_id}'}
    payment_id, refund_id = _int(meta.get('payment_id')), _int(meta.get('refund_id'))
    if not booking_id and payment_id:
        booking_id = Payment.objects.filter(pk=payment_id).values_list('booking_id', flat=True).first()
    if not booking_id and refund_id:
        booking_id = Refund.objects.filter(pk=refund_id).values_list('payment__booking_id', flat=True).first()
    if booking_id and Booking.objects.filter(pk=booking_id).exists():
        return {'label': f'Booking {booking_id}', 'href': f'/admin/bookings/{booking_id}'}
    if booking_id:
        return None  # the booking is gone: never a link to a page that cannot open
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
    gone = bool(state and state.item_gone)
    return {'id': alert.id, 'what': alert.action[len(PREFIX):], 'body': _one_stop(str(meta.get('body') or '')),
            'when': alert.created_at, 'link': None if gone else alert_link(alert), 'gone': gone,
            'closed_note': (state.closed_note if state else '') or '',
            'read': bool(state and (state.read_at or state.done_at)), 'done': bool(state and state.done_at)}


def _one_stop(text: str) -> str:
    """"cannot be sent yet.." -> "cannot be sent yet." (alert bodies joined from parts never end in two)."""
    import re

    return re.sub(r'(?<!\.)\.\.(?!\.)', '.', text)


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
