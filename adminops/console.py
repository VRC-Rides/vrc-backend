"""Admin console API (/api/admin/...): overview, search, people, cars, sale listings, history and the admin team.

Every view checks the caller on the server: admins only, and the admin team only for super admins. Every change
is written to the history (adminops.audit.record) with who, what, when, before, after and the reason.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from vrcrides.access import is_admin, is_super_admin

from . import alerts as alert_list
from .audit import record
from .history_text import ObjectNames, action_label, change_text, details_text, technical_text

User = get_user_model()
PAGE_SIZE = 25
SUSPENDED_HOLD_REASON = 'Owner account suspended'
UPCOMING = ('requested', 'awaiting_payment', 'held', 'confirmed')


class IsConsoleAdmin(BasePermission):
    def has_permission(self, request, view):
        return is_admin(request.user)


class IsSuperAdmin(BasePermission):
    def has_permission(self, request, view):
        return is_super_admin(request.user)


def _reason(request) -> str:
    reason = (request.data.get('reason') or '').strip()
    if not reason:
        raise ValidationError({'reason': 'Give a reason. It is kept in the history.'})
    return reason[:2000]


def _page(request, queryset, row, rows=None):
    try:
        page = max(1, int(request.query_params.get('page') or 1))
    except ValueError:
        page = 1
    total = queryset.count()
    items = queryset[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    results = rows(items) if rows else [row(i) for i in items]
    return {'count': total, 'page': page, 'pages': max(1, -(-total // PAGE_SIZE)), 'results': results}


def _sort(request, queryset, allowed: dict, default: str):
    key = request.query_params.get('sort') or default
    field = allowed.get(key.lstrip('-'))
    if not field:
        field, key = allowed[default.lstrip('-')], default
    return queryset.order_by(f'-{field}' if key.startswith('-') else field)


def _name(user) -> str:
    if user is None:
        return ''
    return f'{user.first_name} {user.last_name}'.strip() or user.email


def _owner(vehicle):
    org = vehicle.organization
    return org.owner if org and org.owner_id else None


# ---------------------------------------------------------------- counts, overview, search

def menu_counts() -> dict:
    from bookings.models import Booking
    from insurance.models import BookingInsurance, InsurancePolicy
    from marketplace.models import SaleListing
    from messaging.models import Report
    from payments.models import Deposit, Payment, Refund
    from trips.models import DamageClaim
    from users.models import DriverLicense, KYCProfile

    approvals = (KYCProfile.objects.filter(status='pending').count()
                 + DriverLicense.objects.filter(status='pending').count()
                 + InsurancePolicy.objects.filter(status='pending').count()
                 + BookingInsurance.objects.filter(status='submitted').count())
    money = (Refund.objects.filter(status=Refund.Status.FAILED).count()
             + Payment.objects.filter(dispute_status=Payment.DisputeStatus.OPEN).count()
             + Deposit.objects.filter(status=Deposit.Status.FAILED).count())
    queues = booking_queues()
    return {
        'approvals': approvals,
        'bookings': len(queues['admin']),
        'waiting_owner': len(queues['owner']),
        'claims': DamageClaim.objects.filter(status=DamageClaim.Status.OPEN).count(),
        'reports': Report.objects.filter(status=Report.Status.OPEN).count(),
        'people': User.objects.filter(suspended_at__isnull=False, is_guest=False).count(),
        'cars': _vehicles().filter(hidden_at__isnull=False).count(),
        'listings': SaleListing.objects.filter(hidden_at__isnull=False).count(),
        'money': money,
        'alerts': alert_list.open_count(),
    }


def suspended_trips():
    """Upcoming or held trips where one side is suspended: an admin decides (never canceled automatically)."""
    from bookings.models import Booking

    return list(Booking.objects.filter(status__in=UPCOMING).filter(
        Q(user__suspended_at__isnull=False) | Q(vehicle__organization__owner__suspended_at__isnull=False)
    ).select_related('user', 'vehicle', 'vehicle__organization__owner').order_by('start_at'))


def booking_queues() -> dict:
    """The one rule for booking work. `admin`: card holds waiting on a license or insurance check, plus trips of a
    suspended person. `owner`: requests and card holds only the owner can answer; that is not admin work, so it never adds to a red number.
    A booking is in one list only. The menu, the Overview and the Bookings list all use this."""
    from bookings.models import Booking

    from trips.eligibility import awaiting

    admin_ids, owner_ids = set(), set(Booking.objects.filter(status='requested').values_list('id', flat=True))
    # A held card is admin work only while a check admin does (license, insurance) is open, or when nothing is
    # left to wait for and the charge did not go through. Held and waiting only for the owner is the owner's turn.
    for booking in Booking.objects.filter(status='held').select_related('vehicle', 'user'):
        (owner_ids if awaiting(booking) == ['owner'] else admin_ids).add(booking.id)
    admin_ids |= {b.id for b in suspended_trips()}
    owner_ids -= admin_ids
    return {'admin': admin_ids, 'owner': owner_ids}


def bookings_needing_action() -> set:
    return booking_queues()['admin']


def bookings_waiting_for_owner() -> set:
    return booking_queues()['owner']


class CountsView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        return Response({**menu_counts(), 'is_super_admin': is_super_admin(request.user)})


class OverviewView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        from bookings.models import Booking
        from payments.models import Deposit, Payment
        from trips.models import DamageClaim
        from users.models import DriverLicense, KYCProfile

        now = timezone.now()
        try:
            days = min(365, max(1, int(request.query_params.get('days') or 30)))
        except ValueError:
            days = 30
        since = now - timedelta(days=days)
        day_end = now + timedelta(hours=24)
        urgent = []
        for lic in DriverLicense.objects.filter(status='pending').select_related('user').order_by('submitted_at')[:20]:
            held = Booking.objects.filter(user=lic.user, status='held').order_by('expires_at').first()
            urgent.append({'kind': 'license', 'id': lic.id, 'title': f"Driver's license: {_name(lic.user)}",
                           'since': lic.submitted_at, 'deadline': held.expires_at if held else None,
                           'deadline_text': _car_time(held.vehicle, held.expires_at) if held else '',
                           'booking': held.id if held else None, 'link': f'/admin/approvals?license={lic.id}'})
        for kyc in KYCProfile.objects.filter(status='pending').select_related('user').order_by('submitted_at')[:20]:
            urgent.append({'kind': 'owner_verification', 'id': kyc.id, 'title': f'Owner verification: {_name(kyc.user)}',
                           'since': kyc.submitted_at, 'deadline': None, 'booking': None,
                           'link': f'/admin/approvals?kyc={kyc.id}'})
        for claim in DamageClaim.objects.filter(status='open').select_related('booking__vehicle')[:20]:
            urgent.append({'kind': 'claim', 'id': claim.id, 'title': f'Damage claim: {claim.booking.vehicle.name}',
                           'since': claim.created_at, 'deadline': claim.answer_due_at, 'booking': claim.booking_id,
                           'deadline_text': _car_time(claim.booking.vehicle, claim.answer_due_at),
                           'link': f'/admin/claims/{claim.id}'})
        for booking in suspended_trips():
            urgent.append({'kind': 'suspended_trip', 'id': booking.id,
                           'title': f'Trip with a suspended person: {booking.vehicle.name}', 'since': None,
                           'deadline': booking.start_at, 'booking': booking.id, 'link': f'/admin/bookings/{booking.id}',
                           'deadline_text': _car_time(booking.vehicle, booking.start_at)})
        covered = {u['booking'] for u in urgent if u['booking']}
        queues = booking_queues()
        for booking in Booking.objects.filter(pk__in=queues['admin'] - covered).select_related(
                'vehicle', 'user').order_by('start_at'):
            urgent.append({'kind': 'booking_hold', 'id': booking.id,
                           'title': f'Booking waiting for approval: {booking.vehicle.name}',
                           'since': booking.created_at, 'deadline': booking.expires_at, 'booking': booking.id,
                           'link': f'/admin/bookings/{booking.id}',
                           'deadline_text': _car_time(booking.vehicle, booking.expires_at) if booking.expires_at else ''})
        waiting_owner = [{'id': b.id, 'car': b.vehicle.name, 'renter': _name(b.user), 'since': b.created_at,
                          'link': f'/admin/bookings/{b.id}'}
                         for b in Booking.objects.filter(pk__in=queues['owner']).select_related(
                             'vehicle', 'user').order_by('created_at')]
        urgent.sort(key=lambda u: (u['deadline'] is None, u['deadline'] or u['since'] or now))

        def trip(b):
            return {'id': b.id, 'car': b.vehicle.name, 'renter': _name(b.user), 'start_at': b.start_at,
                    'end_at': b.end_at, 'status': b.status, 'timezone': b.vehicle.timezone}

        starting = Booking.objects.filter(status='confirmed', start_at__gte=now - timedelta(hours=6),
                                          start_at__lt=day_end).select_related('vehicle', 'user')
        returning = Booking.objects.filter(status='in_progress', end_at__lt=day_end).select_related('vehicle', 'user')
        from payments.money import totals_by_currency

        # Commission counts only on money kept after refunds, and currencies are never added together.
        paid = Payment.objects.filter(status__in=('succeeded', 'success', 'refunded'), captured_at__gte=since)
        paid_out = Payment.objects.filter(payout_status='paid', updated_at__gte=since)
        return Response({
            'counts': menu_counts(),
            'urgent': urgent[:40],
            'waiting_for_owner': waiting_owner,
            'starting_today': [trip(b) for b in starting],
            'returning_today': [trip(b) for b in returning],
            'failures': {
                'deposits': Deposit.objects.filter(status=Deposit.Status.FAILED, booking__status__in=(
                    'confirmed', 'in_progress')).count(),
                'payments': Payment.objects.filter(status='failed', created_at__gte=since).count(),
            },
            'figures': {
                'days': days,
                'bookings': Booking.objects.filter(created_at__gte=since).exclude(
                    status__in=('expired', 'awaiting_payment')).count(),
                'currencies': totals_by_currency(paid, payouts_paid=paid_out),
            },
        })


class SearchView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        from bookings.models import Booking

        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response({'people': [], 'bookings': [], 'cars': []})
        people = User.objects.filter(is_guest=False).filter(
            Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))[:8]
        bookings = Booking.objects.select_related('vehicle', 'user')
        bookings = bookings.filter(pk=int(q)) if q.isdigit() else bookings.filter(
            Q(user__email__icontains=q) | Q(vehicle__make__icontains=q) | Q(vehicle__model__icontains=q))
        cars = _vehicles().filter(Q(make__icontains=q) | Q(model__icontains=q) | Q(registration_number__icontains=q)
                                  | Q(organization__owner__email__icontains=q))[:8]
        return Response({
            'people': [{'id': str(u.id), 'name': _name(u), 'email': u.email} for u in people],
            'bookings': [{'id': b.id, 'car': b.vehicle.name, 'renter': _name(b.user), 'status': b.status}
                         for b in bookings.order_by('-id')[:8]],
            'cars': [{'id': v.id, 'name': v.name, 'owner': _name(_owner(v))} for v in cars],
        })


# ---------------------------------------------------------------- people

def _person_row(u):
    return {'id': str(u.id), 'name': _name(u), 'email': u.email, 'country': u.country,
            'is_admin': u.is_platform_admin, 'is_super_admin': u.is_superuser, 'suspended': bool(u.suspended_at),
            'suspended_at': u.suspended_at, 'created_at': u.created_at,
            'trips': getattr(u, 'trip_count', None), 'cars': getattr(u, 'car_count', None),
            'email_stopped': _email_stopped(u), 'email_stopped_at': u.email_suppressed_at}


def _email_stopped(u) -> str:
    """Why no email goes to this person ('' when it does): Amazon reported a bounce or a spam complaint."""
    from notifications.ses_events import STOPPED_WORDS

    if not u.email_suppressed:
        return ''
    return STOPPED_WORDS.get(u.email_suppressed_reason, 'Emails stopped')


class PeopleView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        p = request.query_params
        qs = User.objects.filter(is_guest=False, deleted_at__isnull=True).annotate(
            trip_count=Count('bookings', distinct=True),
            car_count=Count('owned_organizations__vehicles', distinct=True))
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
        state = p.get('state')
        if state == 'suspended':
            qs = qs.filter(suspended_at__isnull=False)
        elif state == 'admins':
            qs = qs.filter(Q(role='admin') | Q(is_superuser=True))
        elif state == 'owners':
            qs = qs.filter(car_count__gt=0)
        elif state == 'renters':
            qs = qs.filter(trip_count__gt=0)
        elif state == 'email_stopped':
            qs = qs.filter(email_suppressed=True)
        qs = _sort(request, qs, {'created': 'created_at', 'name': 'first_name', 'email': 'email',
                                 'trips': 'trip_count'}, '-created')
        return Response(_page(request, qs, _person_row))


class PersonView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request, pk):
        from bookings.models import Booking
        from marketplace.models import SaleListing
        from messaging.models import Report
        from trips.models import DamageClaim
        from users.models import DriverLicense, KYCProfile

        user = get_object_or_404(User, pk=pk, is_guest=False)
        cars = _vehicles().filter(organization__owner=user)
        trips = Booking.objects.filter(user=user).select_related('vehicle').order_by('-start_at')[:50]
        hosted = Booking.objects.filter(vehicle__organization__owner=user).select_related(
            'vehicle', 'user').order_by('-start_at')[:50]
        lic = DriverLicense.objects.filter(user=user).first()
        kyc = KYCProfile.objects.filter(user=user).first()
        claims = DamageClaim.objects.filter(Q(booking__user=user) | Q(booking__vehicle__organization__owner=user)).select_related('booking')
        reports = Report.objects.filter(reporter=user)
        return Response({
            **_person_row(user),
            'suspended_reason': user.suspended_reason,
            'email_verified': user.email_verified,
            'license': None if lic is None else {'id': lic.id, 'status': lic.status, 'expiry_date': lic.expiry_date},
            'owner_verification': None if kyc is None else {'id': kyc.id, 'status': kyc.status},
            'trips': [{'id': b.id, 'car': b.vehicle.name, 'start_at': b.start_at, 'status': b.status,
                       'timezone': b.vehicle.timezone} for b in trips],
            'hosted': [{'id': b.id, 'car': b.vehicle.name, 'renter': _name(b.user), 'start_at': b.start_at,
                        'status': b.status, 'timezone': b.vehicle.timezone} for b in hosted],
            'cars': [_car_row(v) for v in cars],
            'listings': [_listing_row(s) for s in SaleListing.objects.filter(organization__owner=user)],
            'claims': [{'id': c.id, 'booking': c.booking_id, 'status': c.status,
                        'amount_requested': str(c.amount_requested),
                        'currency': c.booking.currency} for c in claims],
            'reports_made': [{'id': r.id, 'kind': r.kind, 'status': r.status} for r in reports],
            'history': _history_rows(_history_for('user', user.pk)[:30]),
        })


def suspend_person(*, admin, user, reason: str):
    from bookings.models import Booking
    from notifications.services import notify
    from payments.models import Payment
    from payments.services import hold_payout

    if user.pk == admin.pk:
        raise ValidationError('You cannot suspend your own account.')
    if user.is_platform_admin:
        raise ValidationError('Remove the admin role first (Admin team, super admin only).')
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        if locked.suspended_at:
            raise ValidationError('This person is already suspended.')
        locked.suspended_at = timezone.now()
        locked.suspended_reason = reason
        locked.save(update_fields=['suspended_at', 'suspended_reason'])
        # New payouts wait for an admin; money already owed stays recorded on each payment.
        for payment in Payment.objects.filter(organization__owner=locked, payout_status__in=('pending', 'failed'),
                                              payout_hold=False):
            hold_payout(payment, SUSPENDED_HOLD_REASON)
        record(actor=admin, action='person.suspend', obj=locked, before='active', after='suspended', reason=reason)
        upcoming = list(Booking.objects.filter(status__in=UPCOMING).filter(
            Q(user=locked) | Q(vehicle__organization__owner=locked)).select_related('vehicle__organization__owner',
                                                                                    'user'))
    notify(user=locked, event='account_suspended', context={'reason': reason})
    for booking in upcoming:
        other = _owner(booking.vehicle) if booking.user_id == locked.pk else booking.user
        if other is not None:
            # The other person learns only what they need: the booking is being reviewed, nothing about why.
            notify(user=other, event='booking_under_review', context={'booking_id': booking.id,
                                                                      'vehicle_name': booking.vehicle.name})
    return locked


def restore_person(*, admin, user, reason: str):
    from notifications.services import notify

    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=user.pk)
        if not locked.suspended_at:
            raise ValidationError('This person is not suspended.')
        before = locked.suspended_reason
        locked.suspended_at = None
        locked.suspended_reason = ''
        locked.save(update_fields=['suspended_at', 'suspended_reason'])
        record(actor=admin, action='person.restore', obj=locked, before='suspended', after='active', reason=reason,
               extra={'suspended_reason': before})
    notify(user=locked, event='account_restored', context={})
    return locked


class PersonActionView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk, verb):
        user = get_object_or_404(User, pk=pk, is_guest=False)
        reason = _reason(request)
        if verb == 'suspend':
            suspend_person(admin=request.user, user=user, reason=reason)
        elif verb == 'restore':
            restore_person(admin=request.user, user=user, reason=reason)
        else:
            raise ValidationError('Unknown action.')
        user.refresh_from_db()
        return Response(_person_row(user))


# ---------------------------------------------------------------- cars and sale listings

def _vehicles():
    from assets.models import Vehicle

    return Vehicle.objects.select_related('organization__owner')


def _car_row(v):
    owner = _owner(v)
    state = ('hidden' if v.hidden_at else 'draft' if (not v.is_active and v.published_at is None)
             else 'listed' if v.is_active else 'off')
    return {'id': v.id, 'name': v.name, 'owner': _name(owner), 'owner_id': str(owner.id) if owner else None,
            'city': v.city, 'state': state, 'hidden_reason': v.hidden_reason, 'daily_rate': str(v.daily_rate),
            'currency': v.currency,
            'owner_suspended': bool(owner and owner.suspended_at)}


def _listing_row(s):
    owner = s.organization.owner if s.organization_id and s.organization.owner_id else None
    return {'id': s.id, 'title': str(s), 'owner': _name(owner), 'owner_id': str(owner.id) if owner else None,
            'status': s.status, 'hidden': bool(s.hidden_at), 'hidden_reason': s.hidden_reason,
            'asking_price': str(getattr(s, 'asking_price', '') or ''), 'currency': s.currency,
            'owner_suspended': bool(owner and owner.suspended_at)}


class CarsView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        p = request.query_params
        qs = _vehicles()
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(make__icontains=q) | Q(model__icontains=q) | Q(city__icontains=q)
                           | Q(organization__owner__email__icontains=q))
        state = p.get('state')
        if state == 'hidden':
            qs = qs.filter(hidden_at__isnull=False)
        elif state == 'listed':
            qs = qs.filter(is_active=True, hidden_at__isnull=True)
        elif state == 'draft':
            qs = qs.filter(is_active=False, published_at__isnull=True)
        qs = _sort(request, qs, {'created': 'id', 'name': 'make', 'rate': 'daily_rate'}, '-created')
        return Response(_page(request, qs, _car_row))


class ListingsView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        from marketplace.models import SaleListing

        p = request.query_params
        qs = SaleListing.objects.select_related('organization__owner')
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(make__icontains=q) | Q(model__icontains=q) | Q(organization__owner__email__icontains=q))
        state = p.get('state')
        if state == 'hidden':
            qs = qs.filter(hidden_at__isnull=False)
        elif state:
            qs = qs.filter(status=state)
        qs = _sort(request, qs, {'created': 'id', 'price': 'asking_price'}, '-created')
        return Response(_page(request, qs, _listing_row))


def _set_hidden(*, admin, obj, hide: bool, reason: str, kind: str):
    from notifications.services import notify

    model = type(obj)
    with transaction.atomic():
        locked = model.objects.select_for_update(of=('self',)).get(pk=obj.pk)
        if bool(locked.hidden_at) == hide:
            raise ValidationError('Already hidden.' if hide else 'This is not hidden.')
        locked.hidden_at = timezone.now() if hide else None
        locked.hidden_reason = reason if hide else ''
        locked.save(update_fields=['hidden_at', 'hidden_reason'])
        record(actor=admin, action=f'{kind}.{"hide" if hide else "restore"}', obj=locked,
               before='shown' if hide else 'hidden', after='hidden' if hide else 'shown', reason=reason)
    org = locked.organization
    if org and org.owner_id:
        name = locked.name if kind == 'car' else str(locked)
        # The email shows the car (or sale listing) it is about: its photo and name, never a trip.
        which = {'vehicle_id': locked.pk} if kind == 'car' else {'sale_listing_id': locked.pk}
        notify(user=org.owner, event='listing_hidden' if hide else 'listing_restored',
               context={'listing_name': name, 'reason': reason, 'what': 'car' if kind == 'car' else 'sale listing',
                        **which})
    return locked


class CarActionView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk, verb):
        if verb not in ('hide', 'restore'):
            raise ValidationError('Unknown action.')
        car = get_object_or_404(_vehicles(), pk=pk)
        car = _set_hidden(admin=request.user, obj=car, hide=verb == 'hide', reason=_reason(request), kind='car')
        return Response(_car_row(car))


class ListingActionView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk, verb):
        from marketplace.models import SaleListing

        if verb not in ('hide', 'restore'):
            raise ValidationError('Unknown action.')
        listing = get_object_or_404(SaleListing.objects.select_related('organization__owner'), pk=pk)
        listing = _set_hidden(admin=request.user, obj=listing, hide=verb == 'hide', reason=_reason(request),
                              kind='sale_listing')
        return Response(_listing_row(listing))


# ---------------------------------------------------------------- suspended trips, payouts

class SuspendedTripsView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        return Response([{'id': b.id, 'car': b.vehicle.name, 'renter': _name(b.user),
                          'owner': _name(_owner(b.vehicle)), 'start_at': b.start_at, 'status': b.status,
                          'timezone': b.vehicle.timezone,
                          'suspended': 'renter' if b.user.suspended_at else 'owner'} for b in suspended_trips()])


class TripDecisionView(APIView):
    """Keep or cancel an upcoming trip of a suspended person. Cancel follows the normal refund rules."""

    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk):
        from bookings.models import Booking
        from bookings.services import BookingError, cancel_booking

        booking = get_object_or_404(Booking.objects.select_related('vehicle__organization__owner', 'user'), pk=pk)
        reason = _reason(request)
        decision = request.data.get('decision')
        if decision == 'keep':
            record(actor=request.user, action='booking.keep_after_suspension', obj=booking, before=booking.status,
                   after=booking.status, reason=reason)
            return Response({'id': booking.id, 'status': booking.status})
        if decision != 'cancel':
            raise ValidationError({'decision': 'Choose keep or cancel.'})
        before = booking.status
        try:
            booking = cancel_booking(booking, user=request.user, reason=reason, as_role='admin')
        except BookingError as exc:
            raise ValidationError(str(exc)) from exc
        record(actor=request.user, action='booking.cancel', obj=booking, before=before, after=booking.status,
               reason=reason)
        return Response({'id': booking.id, 'status': booking.status})


class ReleasePayoutView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk):
        from payments.models import Payment
        from payments.services import release_payout_hold

        payment = get_object_or_404(Payment.objects.select_related('organization__owner'), pk=pk)
        reason = _reason(request)
        owner = payment.organization.owner if payment.organization_id else None
        if owner is not None and owner.suspended_at:
            raise ValidationError('Restore the owner first; payouts to a suspended owner stay on hold.')
        if not payment.payout_hold:
            raise ValidationError('This payout is not on hold.')
        before = payment.payout_hold_reason
        release_payout_hold(payment)
        record(actor=request.user, action='payout.release', obj=payment, before=before, after='released',
               reason=reason)
        return Response({'id': payment.id, 'payout_hold': False})


def _car_time(vehicle, moment) -> str:
    """A deadline in the car's own time with the zone named (the one rule for every deadline)."""
    if vehicle is None or moment is None:
        return ''
    from bookings.services import local_time_text

    return local_time_text(vehicle, moment)


# ---------------------------------------------------------------- history

def _history_for(object_type, object_id):
    from .models import AuditLog

    return AuditLog.objects.filter(object_type=object_type, object_id=str(object_id)).select_related('actor')


def _history_row(a, names=None):
    names = names or ObjectNames([a])
    return {'id': a.id, 'when': a.created_at, 'actor': _name(a.actor) if a.actor else 'System',
            'actor_id': str(a.actor_id) if a.actor_id else None, 'action': a.action,
            'action_text': action_label(a.action), 'object_type': a.object_type, 'object_id': a.object_id,
            'object': names.get(a.object_type, a.object_id), 'before': a.before, 'after': a.after,
            'change': change_text(a.before, a.after), 'details': details_text(a.metadata), 'reason': a.reason,
            'technical': technical_text(a.metadata, a.object_type, a.object_id)}


def _history_rows(entries):
    entries = list(entries)
    names = ObjectNames(entries)
    return [_history_row(a, names) for a in entries]


class HistoryView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        from .models import AuditLog

        p = request.query_params
        qs = AuditLog.objects.select_related('actor')
        if p.get('admins_only', '1') != '0':
            qs = qs.exclude(actor__isnull=True)
        for key, field in (('object_type', 'object_type'), ('object_id', 'object_id')):
            if p.get(key):
                qs = qs.filter(**{field: p[key]})
        if p.get('action'):
            qs = qs.filter(action__icontains=p['action'])
        if p.get('actor'):
            qs = qs.filter(Q(actor__email__icontains=p['actor']) | Q(actor__first_name__icontains=p['actor']))
        qs = _sort(request, qs, {'when': 'created_at'}, '-when')
        return Response(_page(request, qs, _history_row, rows=_history_rows))


# ---------------------------------------------------------------- one booking (admin view)

class BookingCaseView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request, pk):
        from bookings.models import Booking

        from .booking_case import booking_case

        booking = get_object_or_404(Booking.objects.select_related('vehicle__organization__owner', 'user'), pk=pk)
        return Response(booking_case(booking))


# ---------------------------------------------------------------- alerts

class AlertsView(APIView):
    permission_classes = [IsConsoleAdmin]

    def get(self, request):
        state = request.query_params.get('state') or 'open'
        qs = alert_list.alert_queryset().select_related('state')
        if state == 'open':
            qs = qs.exclude(state__done_at__isnull=False)
        elif state == 'done':
            qs = qs.filter(state__done_at__isnull=False)
        data = _page(request, qs, alert_list.alert_row)
        data['open_count'] = alert_list.open_count()
        return Response(data)


class AlertActionView(APIView):
    permission_classes = [IsConsoleAdmin]

    def post(self, request, pk, verb):
        if verb not in ('read', 'done', 'reopen'):
            raise ValidationError('Unknown action.')
        alert = get_object_or_404(alert_list.alert_queryset(), pk=pk)
        alert_list.mark(alert, verb, request.user)
        alert = alert_list.alert_queryset().select_related('state').get(pk=pk)
        return Response({**alert_list.alert_row(alert), 'open_count': alert_list.open_count()})


# ---------------------------------------------------------------- admin team (super admins only)

class TeamView(APIView):
    permission_classes = [IsSuperAdmin]

    def get(self, request):
        admins = User.objects.filter(Q(role='admin') | Q(is_superuser=True)).order_by('email')
        return Response([{**_person_row(u), 'mfa_enrolled': bool(u.mfa_secret)} for u in admins])

    def post(self, request):
        email = (request.data.get('email') or '').strip()
        reason = _reason(request)
        user = User.objects.filter(email__iexact=email, is_guest=False, deleted_at__isnull=True).first()
        if user is None:
            raise ValidationError({'email': 'No account with that email. The person signs up first.'})
        if user.is_platform_admin:
            raise ValidationError({'email': 'Already an admin.'})
        if user.suspended_at:
            raise ValidationError({'email': 'Restore this person first.'})
        before = user.role
        User.objects.filter(pk=user.pk).update(role='admin', is_staff=True)
        record(actor=request.user, action='admin.grant', obj=user, before=before, after='admin', reason=reason)
        user.refresh_from_db()
        return Response(_person_row(user), status=201)


class TeamMemberView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk, verb):
        user = get_object_or_404(User, pk=pk)
        reason = _reason(request)
        if verb != 'revoke':
            raise ValidationError('Unknown action.')
        if user.pk == request.user.pk:
            raise ValidationError('You cannot remove your own admin role.')
        if not user.is_platform_admin:
            raise ValidationError('This person is not an admin.')
        if user.is_superuser and User.objects.filter(is_superuser=True).count() <= 1:
            raise ValidationError('The last super admin cannot be removed.')
        before = 'super admin' if user.is_superuser else 'admin'
        User.objects.filter(pk=user.pk).update(role='member', is_staff=False, is_superuser=False,
                                               session_version=user.session_version + 1)
        record(actor=request.user, action='admin.revoke', obj=user, before=before, after='member', reason=reason)
        user.refresh_from_db()
        return Response(_person_row(user))

