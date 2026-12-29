"""Everything around one booking for an admin: conversation, pickup and return records, claims, and a timeline."""

from .history_text import action_label, change_text
from .models import AuditLog


def _name(user) -> str:
    if user is None:
        return 'Someone'
    return f'{user.first_name} {user.last_name}'.strip() or user.email


def _status(text: str) -> str:
    return (text or 'none').replace('_', ' ')


def booking_case(booking) -> dict:
    from messaging.models import Message
    from trips.models import DamageClaim, TripCheck

    owner = booking.vehicle.organization.owner if booking.vehicle.organization_id else None
    messages = Message.objects.filter(conversation__booking=booking).select_related('sender').order_by(
        'created_at', 'id')
    conversation = [{
        'id': m.id, 'sender': _name(m.sender),
        'role': 'renter' if m.sender_id == booking.user_id else 'owner' if owner and m.sender_id == owner.pk else 'admin',
        'body': m.body, 'when': m.created_at} for m in messages]

    checks = TripCheck.objects.filter(booking=booking).select_related('recorded_by').prefetch_related('photos')
    records = [{
        'id': c.id, 'kind': c.kind, 'party': c.party, 'by': _name(c.recorded_by), 'odometer': c.odometer,
        'fuel_level': c.fuel_level, 'notes': c.notes, 'confirms_other': c.confirms_other,
        'correction_note': c.correction_note, 'when': c.created_at,
        'photos': [{'id': p.id, 'kind': p.kind} for p in c.photos.all()]} for c in checks]

    claim_qs = DamageClaim.objects.filter(booking=booking).prefetch_related('photos')
    claims = [{
        'id': c.id, 'status': c.status, 'amount_requested': str(c.amount_requested),
        'capture_amount': str(c.capture_amount), 'description': c.description, 'decision_note': c.decision_note,
        'when': c.created_at, 'photos': [{'id': p.id, 'by': p.by} for p in c.photos.all()]} for c in claim_qs]

    timeline = []
    for e in booking.events.select_related('actor'):
        who = _name(e.actor) if e.actor else 'System'
        text = f'Status: {_status(e.from_status)}, then {_status(e.to_status)}'
        timeline.append({'when': e.created_at, 'who': who, 'text': text, 'reason': e.reason, 'source': 'booking'})
    claim_ids = [str(c['id']) for c in claims]
    audits = AuditLog.objects.filter(object_type='booking', object_id=str(booking.pk)).select_related('actor')
    if claim_ids:
        audits = audits | AuditLog.objects.filter(object_type='damageclaim', object_id__in=claim_ids).select_related(
            'actor')
    for a in audits:
        change = change_text(a.before, a.after)
        timeline.append({'when': a.created_at, 'who': _name(a.actor) if a.actor else 'System',
                         'text': action_label(a.action) + (f'. {change}' if change else ''),
                         'reason': a.reason, 'source': 'history'})
    for c in records:
        timeline.append({'when': c['when'], 'who': c['by'], 'source': 'trip', 'reason': '',
                         'text': f"{'Pickup' if c['kind'] == 'check_in' else 'Return'} record added ({c['party']})"})
    for c in claims:
        timeline.append({'when': c['when'], 'who': 'Owner', 'source': 'claim', 'reason': '',
                         'text': f"Damage claim {c['id']} opened"})
    timeline.sort(key=lambda t: t['when'])
    return {'conversation': conversation, 'records': records, 'claims': claims, 'timeline': timeline}
