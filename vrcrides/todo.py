"""What needs me now: one list for the website and the app (GET /api/me/todo/).

Every kind is built from the signed-in user's own rows only. Kinds with nothing to do are left out.
The wording lives here so both clients say the same thing.
"""

from datetime import timedelta

from django.db.models import Q
from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from vrcrides.access import org_ids_for


def _plural(count: int, one: str, many: str) -> str:
    return f'{count} {one if count == 1 else many}'


def _item(kind, rows, *, one, many, single_path, list_path, app_single, app_list, due=None, ids=None):
    """rows: list of objects; ids default to their ids."""
    if not rows:
        return None
    ids = ids if ids is not None else [r.pk for r in rows]
    count = len(ids)
    paired = [(d, r) for d, r in zip(due or [], rows) if d is not None] if due and len(due) == len(rows) else []
    dues = [d for d in (due or []) if d is not None]
    out = {
        'kind': kind,
        'count': count,
        'label': one if count == 1 else many.format(count=count),
        'ids': ids,
        'web_path': single_path(rows[0]) if count == 1 else list_path,
        'app_path': app_single(rows[0]) if count == 1 else app_list,
    }
    if dues:
        out['due_at'] = min(dues).isoformat().replace('+00:00', 'Z')
    if paired:
        # The one rule for deadlines: the car's own time, with the zone named ("Dec 30, 2026, 9:13 AM, Pacific time").
        from bookings.services import local_time_text

        moment, row = min(paired, key=lambda p: p[0])
        vehicle = _vehicle_of(row)
        if vehicle is not None:
            out['due_text'] = local_time_text(vehicle, moment)
        elif getattr(row, 'listing', None) is not None and moment == getattr(row, 'expires_at', None):
            from notifications.facts import _expires_text

            out['due_text'] = _expires_text(row)  # a sale listing without a rental car: the same rule as offers
    return out


def _vehicle_of(row):
    for path in ('vehicle', 'listing.vehicle', 'booking.vehicle'):
        obj = row
        for part in path.split('.'):
            obj = getattr(obj, part, None)
        if obj is not None:
            return obj
    return None


def _booking_path(b):
    return f'/dashboard/bookings/{b.pk}'


def _app_booking(b):
    return f'/booking/{b.pk}'


def _car_label(b):
    return b.vehicle.name or f'{b.vehicle.year} {b.vehicle.make} {b.vehicle.model}'


def _offer_line(text, rows):
    """'1 offer to answer: 1970 Ford Mustang, $18,000' (names the car and the amount when there is one offer)."""
    if len(rows) != 1:
        return text
    from notifications.emails import money_text

    offer = rows[0]
    listing = offer.listing
    car = listing.title
    amount = money_text(offer.currency, offer.amount)
    # Offers are shown in whole dollars on the website and in the app, so the to-do line matches them.
    return f'{text}: {car}, {amount[:-3] if amount.endswith(".00") else amount}'


def build_todo(user) -> list[dict]:
    from assets.models import Vehicle
    from bookings.models import Booking
    from marketplace.models import Offer, SaleListing
    from marketplace.services import publish_issues
    from messaging.models import Message
    from trips.models import DamageClaim, Review, TripCheck
    from users.models import DriverLicense

    now = timezone.now()
    org_ids = org_ids_for(user)
    S = Booking.Status
    as_renter = Booking.objects.filter(user=user).select_related('vehicle')
    as_owner = Booking.objects.filter(vehicle__organization_id__in=org_ids).select_related('vehicle')
    items = []

    def add(item):
        if item:
            items.append(item)

    # 1. Owner: requests to answer (card held, waiting for the owner; or an old-style request).
    rows = list(as_owner.filter(Q(status=S.REQUESTED) | Q(status=S.HELD, owner_approved_at__isnull=True))
                .order_by('expires_at', 'id'))
    add(_item('booking_request', rows, one=f'1 booking request to answer: {rows[0].vehicle.name}' if rows else '',
              many='{count} booking requests to answer', single_path=_booking_path, list_path='/dashboard/renting?as=owner',
              app_single=_app_booking, app_list='/trips', due=[r.expires_at for r in rows]))

    # 2. Seller: offers waiting on me.
    rows = list(Offer.objects.filter(listing__organization_id__in=org_ids, made_by='buyer', status='pending',
                                     expires_at__gt=now).select_related('listing').order_by('expires_at', 'id'))
    add(_item('offer_to_answer', rows, one=_offer_line('1 offer to answer', rows), many='{count} offers to answer',
              single_path=lambda o: f'/dashboard/selling/{o.listing_id}', list_path='/dashboard/selling',
              app_single=lambda o: '/sell', app_list='/sell', due=[r.expires_at for r in rows]))

    # 3. Buyer: counters waiting on me.
    rows = list(Offer.objects.filter(buyer=user, made_by='seller', status='pending', expires_at__gt=now)
                .select_related('listing').order_by('expires_at', 'id'))
    add(_item('counter_to_answer', rows, one=_offer_line('1 counter offer to answer', rows), many='{count} counter offers to answer',
              single_path=lambda o: '/dashboard/buying', list_path='/dashboard/buying',
              app_single=lambda o: '/offers', app_list='/offers', due=[r.expires_at for r in rows]))

    # 4. Renter: accepted, not paid.
    rows = list(as_renter.filter(status=S.AWAITING_PAYMENT).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
                .order_by('expires_at', 'id'))
    add(_item('payment_due', rows, one=f'Pay for your trip: {rows[0].vehicle.name}' if rows else '',
              many='{count} trips to pay for', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[r.expires_at for r in rows]))

    # 5. Pickup within 48 hours (either side).
    both = Q(user=user) | Q(vehicle__organization_id__in=org_ids)
    base = Booking.objects.filter(both).select_related('vehicle').distinct()
    rows = list(base.filter(status=S.CONFIRMED, start_at__gt=now - timedelta(hours=6),
                            start_at__lte=now + timedelta(hours=48)).order_by('start_at'))
    add(_item('trip_starting', rows, one=f'Pickup soon: {rows[0].vehicle.name}' if rows else '',
              many='{count} trips start within 2 days', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[r.start_at for r in rows]))

    # 6. Return within 24 hours.
    rows = list(base.filter(status=S.IN_PROGRESS, end_at__gt=now, end_at__lte=now + timedelta(hours=24))
                .order_by('end_at'))
    add(_item('trip_ending', rows, one=f'Return due soon: {rows[0].vehicle.name}' if rows else '',
              many='{count} trips end within a day', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[r.end_at for r in rows]))

    # 7. Check-in and check-out that I have not recorded.
    def party_of(b):
        return 'renter' if b.user_id == user.id else 'owner'

    done = {(c.booking_id, c.kind, c.party) for c in TripCheck.objects.filter(booking__in=base.filter(
        status__in=[S.CONFIRMED, S.IN_PROGRESS]))}
    opens = now + timedelta(hours=settings.PICKUP_CHECK_OPEN_HOURS)
    rows = [b for b in base.filter(status=S.CONFIRMED, start_at__lte=opens).order_by('start_at')
            if (b.pk, 'check_in', party_of(b)) not in done]
    add(_item('check_in_needed', rows, one=f'Record or confirm the pickup: {rows[0].vehicle.name}' if rows else '',
              many='{count} pickups to record or confirm', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[r.start_at for r in rows]))
    # The return is due, or the other side already recorded it (an early return waits for me too).
    other_returned = {c[0] for c in done if c[1] == 'check_out'}
    rows = [b for b in base.filter(status=S.IN_PROGRESS).order_by('end_at')
            if (b.end_at <= now or b.pk in other_returned) and (b.pk, 'check_out', party_of(b)) not in done]
    add(_item('check_out_needed', rows, one=f'Record or confirm the return: {rows[0].vehicle.name}' if rows else '',
              many='{count} returns to record or confirm', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[r.end_at for r in rows]))

    # 7b. Readings differ and I have not accepted the difference yet.
    from trips.services import step_state

    rows = []
    for b in base.filter(status__in=[S.CONFIRMED, S.IN_PROGRESS]):
        for kind in ('check_in', 'check_out'):
            if f'{party_of(b)}_accepts_difference' in step_state(b, kind)['missing']:
                rows.append(b)
                break
    add(_item('difference_to_accept', rows, one=f'The readings differ: {rows[0].vehicle.name}' if rows else '',
              many='{count} trips where the readings differ', single_path=_booking_path,
              list_path='/dashboard/renting', app_single=_app_booking, app_list='/trips'))

    # 7c. Renter: the deposit hold failed; another card is needed before pickup.
    from payments.models import Deposit

    rows = list(as_renter.filter(status=S.CONFIRMED, deposit__status=Deposit.Status.FAILED, start_at__gt=now)
                .order_by('start_at'))
    add(_item('deposit_card_needed', rows, one=f'Add another card for the deposit: {rows[0].vehicle.name}' if rows
              else '', many='{count} deposits need another card', single_path=_booking_path,
              list_path='/dashboard/renting', app_single=_app_booking, app_list='/trips',
              due=[r.start_at for r in rows]))

    # 8. Renter: an open damage claim on my trip that I have not answered yet.
    claims = list(DamageClaim.objects.filter(booking__user=user, status=DamageClaim.Status.OPEN,
                                             renter_answered_at__isnull=True)
                  .select_related('booking__vehicle').order_by('created_at'))
    bookings_with_claims = list({c.booking_id: c.booking for c in claims}.values())
    add(_item('claim_to_answer', bookings_with_claims,
              one=f'Answer the damage claim: {bookings_with_claims[0].vehicle.name}' if bookings_with_claims else '',
              many='{count} damage claims to answer', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips', due=[c.answer_due_at for c in claims]))

    # 9. Reviews to write (30 days after the trip).
    recent = base.filter(status=S.COMPLETED, completed_at__gte=now - timedelta(days=30)).order_by('-completed_at')
    reviewed = set(Review.objects.filter(author=user, booking__in=recent).values_list('booking_id', flat=True))
    rows = [b for b in recent if b.pk not in reviewed]
    add(_item('review_to_write', rows, one=f'Write a review: {rows[0].vehicle.name}' if rows else '',
              many='{count} reviews to write', single_path=_booking_path, list_path='/dashboard/renting',
              app_single=_app_booking, app_list='/trips'))

    # 10. Unread messages.
    unread = Message.objects.filter(conversation__participants=user, read_at__isnull=True).exclude(sender=user)
    conv_ids = list(unread.order_by().values_list('conversation_id', flat=True).distinct())
    n_unread = unread.count()
    if n_unread:
        single = len(conv_ids) == 1
        items.append({
            'kind': 'unread_messages', 'count': n_unread,
            'label': _plural(n_unread, 'unread message', 'unread messages'),
            'ids': conv_ids,
            'web_path': f'/dashboard/messages/{conv_ids[0]}' if single else '/dashboard/messages',
            'app_path': f'/messages/{conv_ids[0]}' if single else '/inbox',
        })

    # 11. Renter: a request waiting but no approved licence for a self-drive car.
    licence = DriverLicense.objects.filter(user=user).first()
    if licence is None or licence.status != DriverLicense.Status.APPROVED:
        rows = list(as_renter.filter(status__in=[S.REQUESTED, S.AWAITING_PAYMENT, S.HELD, S.CONFIRMED],
                                     end_at__gt=now, vehicle__drive_mode='self_drive').order_by('start_at'))
        if rows:
            why = 'is waiting for review' if licence and licence.status == DriverLicense.Status.PENDING else 'is needed'
            items.append({
                'kind': 'license_needed', 'count': 1,
                'label': f"Your driver's license {why} before your self-drive booking is confirmed",
                'ids': [r.pk for r in rows], 'web_path': '/dashboard/identity', 'app_path': '/settings/documents',
            })

    # 12. Owner: payouts not ready while I have a car.
    if org_ids:
        from payments.models import OrganizationPaymentSettings

        has_car = Vehicle.objects.filter(organization_id__in=org_ids).exists()
        if has_car:
            ready = any(s.payouts_ready for s in OrganizationPaymentSettings.objects.filter(organization_id__in=org_ids))
            if not ready:
                items.append({
                    'kind': 'payouts_setup', 'count': 1,
                    'label': 'Set up payouts so your cars can be rented',
                    'ids': [], 'web_path': '/dashboard/payouts', 'app_path': '/settings',
                })

    # 13. Drafts with something missing.
    pieces = []  # (kind, id, name, issues)
    for car in Vehicle.objects.filter(organization_id__in=org_ids).order_by('id'):
        from assets.listing import listing_checklist

        missing = [i['todo'] for i in listing_checklist(car) if not i['done'] and i['code'] in ('daily_rate', 'photo')]
        if missing:
            pieces.append(('car', car.pk, car.name or f'{car.year} {car.make} {car.model}', missing))
    for sale in SaleListing.objects.filter(organization_id__in=org_ids, status=SaleListing.Status.DRAFT).order_by('id'):
        missing = [i for i in publish_issues(sale) if i in ('Set an asking price', 'Add at least one photo')]
        if missing:
            pieces.append(('sale', sale.pk, sale.title, missing))
    if pieces:
        count = len(pieces)
        kind, pk, name, missing = pieces[0]
        if count == 1:
            text = '; '.join(m[0].lower() + m[1:] for m in missing)
            label = f'{name}: {text}'
            web = f'/dashboard/my-cars/{pk}' if kind == 'car' else f'/dashboard/selling/{pk}'
            app = f'/car/{pk}' if kind == 'car' else f'/sell/{pk}'
        else:
            label = f'{count} listings to finish'
            kinds = {p[0] for p in pieces}
            web = '/dashboard/selling' if kinds == {'sale'} else '/dashboard/my-cars'
            app = '/sell'
        items.append({'kind': 'listing_incomplete', 'count': count, 'label': label, 'ids': [p[1] for p in pieces],
                      'web_path': web, 'app_path': app})
    return items


class TodoView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({'items': build_todo(request.user)})
