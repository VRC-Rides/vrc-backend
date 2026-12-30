"""Plain words for the history, made when it is read so entries stored long ago read the same as new ones."""

import re

ACTIONS = {
    'person.suspend': 'Suspended a person',
    'person.restore': 'Restored a person',
    'car.hide': 'Hid a car',
    'car.restore': 'Restored a car',
    'sale_listing.hide': 'Hid a sale listing',
    'sale_listing.restore': 'Restored a sale listing',
    'booking.cancel': 'Canceled a booking',
    'booking.keep_after_suspension': 'Kept a trip of a suspended person',
    'booking.reopen_claims': 'Reopened damage claims on a booking',
    'payout.release': 'Released a payout',
    'payout.retry': 'Retried a payout',
    'refund.retry': 'Retried a refund',
    'admin.grant': 'Added an admin',
    'admin.revoke': 'Removed an admin',
    'damage_claim.decide': 'Decided a damage claim',
    'damage_claim.reopen': 'Reopened a damage claim',
    'license.approve': "Approved a driver's license",
    'license.deny': "Denied a driver's license",
    'kyc.approve': 'Approved an owner verification',
    'kyc.deny': 'Denied an owner verification',
    'policy.verify': 'Verified an insurance policy',
    'policy.reject': 'Rejected an insurance policy',
    'booking_insurance.verify': 'Verified trip insurance',
    'booking_insurance.reject': 'Rejected trip insurance',
    'report.resolved': 'Resolved a report',
    'report.dismissed': 'Dismissed a report',
    'account deleted': 'Account deleted',
    'claim_transfer.retry': 'Retried a claim payment',
    'deposit.release': 'Released a deposit',
}

# Stored status values in plain words ("partly_approved" -> "approved in part").
VALUES = {'partly_approved': 'approved in part', 'in_progress': 'in progress', 'awaiting_payment': 'waiting for payment',
          'held': 'waiting for approval', 'cancelled': 'canceled', 'not_due': 'nothing to pay',
          'pending': 'waiting', 'processing': 'sending'}

_STRIPE = re.compile(r'^(acct|pi|ch|re|tr|po|py|cus|seti|pm|src|txn|evt|in|cs|dp|du|trr)_[A-Za-z0-9_]+$')
_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')


def _technical_key(key: str, value) -> bool:
    """Ids an admin rarely needs: kept behind "Technical details" (Stripe ids, raw ids, request ids)."""
    key = str(key).lower()
    if isinstance(value, str) and (_STRIPE.match(value) or _UUID.match(value)):
        return True
    return 'stripe' in key or key.endswith('_id') or key in ('id', 'request', 'idempotency_key')


def _words(text: str) -> str:
    return ' '.join(text.replace('_', ' ').replace('.', ' ').split())


def action_label(action: str) -> str:
    action = action or ''
    if action in ACTIONS:
        return ACTIONS[action]
    if action.startswith('alert:'):
        return 'Alert:' + action[len('alert:'):]
    if ':' in action:
        head, _, tail = action.partition(':')
        return f'{_words(head).capitalize()}:{tail}'
    if '.' in action:
        noun, _, verb = action.partition('.')
        return f'{_words(verb)} {_words(noun)}'.strip().capitalize()
    return _words(action).capitalize()


def _scalar(value) -> str:
    if value is None or value == '' or value == [] or value == {}:
        return 'none'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, str) and value in VALUES:
        return VALUES[value]
    if isinstance(value, str) and re.fullmatch(r'[a-z]+(_[a-z]+)+', value):
        return _words(value)
    if isinstance(value, (list, tuple)):
        return ', '.join(_scalar(v) for v in value) or 'none'
    if isinstance(value, dict):
        return ', '.join(f'{_words(str(k))} {_scalar(v)}' for k, v in value.items()) or 'none'
    return str(value)


def _plain(value):
    """The one value inside {'value': x}, a bare string or number; None when it is a real set of fields."""
    if isinstance(value, dict):
        if not value:
            return ''
        if set(value) == {'value'}:
            return value['value']
        return None
    return value


def change_text(before, after) -> str:
    """"Status: listed, then hidden". Fields that did not change are left out."""
    b, a = _plain(before), _plain(after)
    if b is not None and a is not None:
        if b in ('', []) and a in ('', []):
            return ''
        return f'Status: {_scalar(b)}, then {_scalar(a)}'
    b = before if isinstance(before, dict) else {'value': before} if before else {}
    a = after if isinstance(after, dict) else {'value': after} if after else {}
    parts = []
    for key in list(dict.fromkeys([*b, *a])):
        if b.get(key) == a.get(key):
            continue
        label = 'Status' if key == 'value' else _words(str(key)).capitalize()
        parts.append(f'{label}: {_scalar(b.get(key))}, then {_scalar(a.get(key))}')
    return '; '.join(parts)


def details_text(metadata) -> str:
    """Extra facts kept with an entry (for example the earlier reason), as short plain lines. Ids are left out
    (see technical_text)."""
    if not isinstance(metadata, dict):
        return ''
    parts = []
    for key, value in metadata.items():
        if value in ('', None, [], {}) or _technical_key(key, value):
            continue
        parts.append(f'{_words(str(key)).capitalize()}: {_scalar(value)}')
    return '; '.join(parts)


def technical_text(metadata, object_type: str = '', object_id: str = '') -> str:
    """Stripe ids and raw ids, shown only behind "Technical details"."""
    parts = [f'{_words(object_type).capitalize()} id: {object_id}'] if object_type and object_id else []
    if isinstance(metadata, dict):
        for key, value in metadata.items():
            if value not in ('', None, [], {}) and _technical_key(key, value):
                parts.append(f'{_words(str(key)).capitalize()}: {_scalar(value)}')
    return '; '.join(parts)


TITLES = {'user': 'Person', 'vehicle': 'Car', 'salelisting': 'Sale listing', 'booking': 'Booking',
          'payment': 'Payment', 'damageclaim': 'Damage claim', 'driverlicense': "Driver's license",
          'kycprofile': 'Owner verification', 'insurancepolicy': 'Insurance policy',
          'bookinginsurance': 'Trip insurance', 'report': 'Report', 'refund': 'Refund', 'deposit': 'Deposit',
          'claimtransfer': 'Claim payment'}


class ObjectNames:
    """Looks up names and links for the objects a page of history is about (a few queries for the whole page)."""

    def __init__(self, entries):
        from django.contrib.auth import get_user_model

        self.cache = {}
        wanted = {}
        for e in entries:
            if e.object_type and e.object_id:
                wanted.setdefault(e.object_type, set()).add(e.object_id)
        ids = lambda t: [i for i in wanted.get(t, ()) if i.isdigit()]  # noqa: E731
        User = get_user_model()
        from assets.models import Vehicle
        from bookings.models import Booking
        from marketplace.models import SaleListing
        from payments.models import Payment
        from payments.models import ClaimTransfer
        from trips.models import DamageClaim

        try:
            for u in User.objects.filter(pk__in=[i for i in wanted.get('user', ()) if len(i) > 8]):
                name = f'{u.first_name} {u.last_name}'.strip() or u.email
                self.cache[('user', str(u.pk))] = (name, f'/admin/people/{u.pk}')
        except Exception:  # noqa: BLE001 - a malformed old id must not break the page
            pass
        for v in Vehicle.objects.filter(pk__in=ids('vehicle')):
            self.cache[('vehicle', str(v.pk))] = (v.name, f'/admin/cars?q={v.name}')
        for s in SaleListing.objects.filter(pk__in=ids('salelisting')):
            self.cache[('salelisting', str(s.pk))] = (str(s), f'/admin/listings?q={s.make}')
        for b in Booking.objects.filter(pk__in=ids('booking')):
            self.cache[('booking', str(b.pk))] = (f'Booking {b.pk}', f'/admin/bookings/{b.pk}')
        for p in Payment.objects.filter(pk__in=ids('payment')):
            self.cache[('payment', str(p.pk))] = (f'Payment {p.pk} (booking {p.booking_id})',
                                                  f'/admin/bookings/{p.booking_id}')
        for t in ClaimTransfer.objects.filter(pk__in=ids('claimtransfer')):
            self.cache[('claimtransfer', str(t.pk))] = (f'Claim payment, booking {t.booking_id}',
                                                        f'/admin/bookings/{t.booking_id}')
        for c in DamageClaim.objects.filter(pk__in=ids('damageclaim')):
            self.cache[('damageclaim', str(c.pk))] = (f'Damage claim {c.pk} (booking {c.booking_id})',
                                                      f'/admin/claims/{c.pk}')

    def get(self, object_type: str, object_id: str) -> dict:
        found = self.cache.get((object_type, str(object_id)))
        if found:
            return {'label': found[0], 'href': found[1]}
        title = TITLES.get(object_type) or _words(object_type).capitalize() or 'Item'
        if object_type == 'user' or _UUID.match(str(object_id or '')):
            return {'label': 'A removed account' if object_type == 'user' else title, 'href': None}
        return {'label': f'{title} {object_id}'.strip(), 'href': None}
