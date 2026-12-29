"""Admin Money lists: payments, refunds, payouts, deposits and claim transfers, each searchable, with status,
date, person, booking and amount, and the action that row allows (release or retry, always with a reason that
is kept in History). Amounts come from payments/money.py and payout_view, like every other money screen."""

from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .audit import record
from .console import IsConsoleAdmin, _name, _page, _reason

KINDS = ('payments', 'refunds', 'payouts', 'deposits', 'claim_transfers')


def _person(user):
    return {'id': str(user.pk), 'name': _name(user)} if user is not None else None


def _booking(booking):
    if booking is None:
        return None
    return {'id': booking.id, 'label': f'Booking {booking.id}', 'car': booking.vehicle.name}


def _search(qs, q: str, *, booking='booking', people=()):
    if not q:
        return qs
    cond = Q(**{f'{booking}__vehicle__make__icontains': q}) | Q(**{f'{booking}__vehicle__model__icontains': q})
    digits = q.lstrip('#').removeprefix('Booking ').strip()
    if digits.isdigit():
        cond |= Q(**{f'{booking}_id': int(digits)}) | Q(pk=int(digits))
    for path in people:
        cond |= (Q(**{f'{path}__first_name__icontains': q}) | Q(**{f'{path}__last_name__icontains': q})
                 | Q(**{f'{path}__email__icontains': q}))
    return qs.filter(cond)


def _payment_row(p):
    from payments.serializers import PaymentSerializer

    return {'kind': 'payments', 'id': p.id, 'status': p.status,
            'status_text': PaymentSerializer().get_status_text(p), 'date': p.captured_at or p.created_at,
            'person': _person(p.customer), 'booking': _booking(p.booking), 'amount': str(p.amount),
            'refunded': str(p.refunded_amount), 'currency': p.currency, 'actions': [], 'note': ''}


def _refund_row(r):
    return {'kind': 'refunds', 'id': r.id, 'status': r.status, 'status_text': r.get_status_display(),
            'date': r.created_at, 'person': _person(r.payment.customer), 'booking': _booking(r.payment.booking),
            'amount': str(r.amount), 'currency': r.currency,
            'actions': ['retry'] if r.status == 'failed' else [], 'note': r.last_error[:300] or r.note[:300]}


def _payout_row(p):
    from payments.payout_view import payout_view

    view = payout_view(p)
    owner = p.organization.owner if p.organization_id else None
    actions = []
    # A hold for an open damage claim or a missing Stripe settlement ends by itself; never released by hand.
    if p.payout_hold and p.payout_hold_reason not in ('Damage claim open', 'Waiting for Stripe settlement'):
        actions.append('release')
    elif p.payout_status == 'failed':
        actions.append('retry')
    return {'kind': 'payouts', 'id': p.id, 'status': 'failed' if p.payout_status == 'failed' else view['state'],
            'status_text': 'Failed' if p.payout_status == 'failed' else view['text'],
            'date': p.payout_due_at or p.updated_at, 'person': _person(owner), 'booking': _booking(p.booking),
            'amount': view['amount'], 'currency': p.currency, 'actions': actions,
            'note': p.payout_last_error[:300] or p.payout_hold_reason}


def _deposit_releasable(d) -> bool:
    from trips.models import DamageClaim

    booking = d.booking
    return (d.status == 'authorized' and booking is not None and booking.status not in ('confirmed', 'in_progress')
            and not DamageClaim.objects.filter(booking=booking, status=DamageClaim.Status.OPEN).exists())


def _deposit_row(d):
    return {'kind': 'deposits', 'id': d.id, 'status': d.status, 'status_text': d.get_status_display()
            if d.status != 'authorized' else 'Held', 'date': d.authorized_at or d.authorize_after or d.created_at,
            'person': _person(d.user), 'booking': _booking(d.booking), 'amount': str(d.amount),
            'captured': str(d.captured_amount), 'currency': d.currency,
            'actions': ['release'] if _deposit_releasable(d) else [], 'note': d.last_error[:300]}


def _transfer_row(t):
    from payments.money import transfer_text

    return {'kind': 'claim_transfers', 'id': t.id, 'status': t.status, 'status_text': transfer_text(t),
            'date': t.sent_at or t.updated_at, 'person': _person(t.organization.owner), 'booking': _booking(t.booking),
            'amount': str(t.amount), 'currency': t.currency, 'claim': t.claim_id,
            'actions': ['retry'] if t.status == 'failed' else [], 'note': t.last_error[:300]}


def _list(kind: str, q: str, status: str):
    from payments.models import ClaimTransfer, Deposit, Payment, Refund

    if kind == 'payments':
        qs = Payment.objects.select_related('customer', 'booking__vehicle').exclude(status='pending')
        qs = _search(qs, q, people=('customer',))
        if status:
            qs = qs.filter(status=status)
        return qs.order_by('-created_at'), _payment_row
    if kind == 'refunds':
        qs = Refund.objects.select_related('payment__customer', 'payment__booking__vehicle')
        qs = _search(qs, q, booking='payment__booking', people=('payment__customer',))
        if status:
            qs = qs.filter(status=status)
        return qs.order_by('-created_at'), _refund_row
    if kind == 'payouts':
        qs = Payment.objects.select_related('organization__owner', 'booking__vehicle').filter(
            status__in=('succeeded', 'success', 'refunded'))
        qs = _search(qs, q, people=('organization__owner',))
        if status == 'failed':
            qs = qs.filter(payout_status='failed')
        elif status == 'on_hold':
            qs = qs.filter(payout_hold=True)
        elif status == 'paid':
            qs = qs.filter(payout_status='paid')
        elif status == 'upcoming':
            qs = qs.filter(payout_status='pending', payout_hold=False)
        return qs.order_by('payout_status', '-updated_at'), _payout_row
    if kind == 'deposits':
        qs = Deposit.objects.select_related('user', 'booking__vehicle')
        qs = _search(qs, q, people=('user',))
        if status:
            qs = qs.filter(status=status)
        return qs.order_by('-created_at'), _deposit_row
    qs = ClaimTransfer.objects.select_related('organization__owner', 'booking__vehicle')
    qs = _search(qs, q, people=('organization__owner',))
    if status:
        qs = qs.filter(status=status)
    return qs.order_by('-created_at'), _transfer_row


class MoneyListView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        kind = request.query_params.get('kind') or 'payments'
        if kind not in KINDS:
            raise ValidationError({'kind': f'One of: {", ".join(KINDS)}.'})
        qs, row = _list(kind, (request.query_params.get('q') or '').strip(),
                        (request.query_params.get('status') or '').strip())
        return Response({'kind': kind, **_page(request, qs, row)})


class MoneyActionView(APIView):
    """POST /api/admin/money/<kind>/<id>/<release|retry>/ with a reason (kept in History)."""

    permission_classes = [IsConsoleAdmin]

    def post(self, request, kind, pk, verb):
        from payments.claim_transfers import retry_claim_transfer
        from payments.models import ClaimTransfer, Deposit, Payment, Refund
        from payments.services import PaymentError

        reason = _reason(request)
        try:
            if kind == 'claim_transfers' and verb == 'retry':
                transfer = retry_claim_transfer(get_object_or_404(ClaimTransfer, pk=pk), actor=request.user,
                                                reason=reason)
                if transfer.status != ClaimTransfer.Status.SENT:
                    raise ValidationError({'detail': f'Not sent: {transfer.last_error}'})
                return Response(_transfer_row(transfer))
            if kind == 'refunds' and verb == 'retry':
                from payments.services import resolve_refund_by_retry

                refund = resolve_refund_by_retry(get_object_or_404(Refund, pk=pk).pk, actor=request.user, note=reason)
                return Response(_refund_row(refund))
            if kind == 'payouts' and verb == 'release':
                from .console import ReleasePayoutView

                return ReleasePayoutView().post(request, pk)
            if kind == 'payouts' and verb == 'retry':
                from payments.tasks import process_host_payout

                payment = get_object_or_404(Payment, pk=pk)
                if payment.payout_status != Payment.PayoutStatus.FAILED:
                    raise ValidationError({'detail': 'Only a failed payout can be retried.'})
                result = process_host_payout(payment.pk)
                payment.refresh_from_db()
                record(actor=request.user, action='payout.retry', obj=payment, before='failed',
                       after=payment.payout_status, reason=reason)
                if result != 'paid':
                    raise ValidationError({'detail': payment.payout_last_error or 'The payout is not due yet.'})
                return Response(_payout_row(payment))
            if kind == 'deposits' and verb == 'release':
                from payments.services import release_deposit

                deposit = get_object_or_404(Deposit.objects.select_related('booking'), pk=pk)
                if not _deposit_releasable(deposit):
                    raise ValidationError({'detail': 'This deposit cannot be released now: the trip is active or '
                                                     'a damage claim is open.'})
                release_deposit(deposit)
                record(actor=request.user, action='deposit.release', obj=deposit, before='authorized',
                       after=deposit.status, reason=reason)
                return Response(_deposit_row(deposit))
        except PaymentError as exc:
            raise ValidationError({'detail': str(exc)}) from exc
        raise ValidationError({'detail': 'This action is not available for this row.'})


class ClaimReopenView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk):
        from trips.models import DamageClaim
        from trips.services import BookingError, reopen_damage_claim

        claim = get_object_or_404(DamageClaim, pk=pk)
        try:
            claim = reopen_damage_claim(claim=claim, admin=request.user, reason=_reason(request))
        except BookingError as exc:
            raise ValidationError({'detail': str(exc)}) from exc
        return Response({'id': claim.id, 'status': claim.status})
