"""Build the QA sample emails (see catalog.py): one dict per email with number, audience, event, subject, text, html.

Samples are filled from real QA records (bookings, offers, saved searches of the made-up test accounts), through the
same compose() and enrich() as real sending, so photos and buttons open real pages. Only test accounts are used
(addresses at example.com, vrcrides.test or the guest placeholder domain), and every greeting says "Sam". Where the
database has no suitable record, the made-up catalog values are used instead."""

import re
from types import SimpleNamespace

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q

from .catalog import ACCOUNT_EVENTS, CATALOG, sample_context
from .compose import compose_parts
from .emails import TOTAL_EVENTS
from .html_email import FOOTER_ACCOUNT, build_html

TEST_DOMAINS = ('@example.com', '@vrcrides.test', '@guest.vrcrides.invalid')
SAMPLE_NAME = 'Sam'
# Emails about the seller's counter-offer: filled from a real counter-offer, not the buyer's first offer.
COUNTER_EVENTS = {('Buyer', 'offer_countered'), ('Seller', 'offer_declined'), ('Seller', 'offer_expired')}
# Events that, in the product, carry no booking: no car, times or amounts box.
NO_BOOKING = frozenset({'welcome', 'account_deletion_requested', 'verification_submitted', 'verification_approved',
                        'verification_rejected', 'new_message', 'owner_payout_failed', 'saved_search_match',
                        'account_suspended', 'account_restored'})
# A hidden or shown-again car: the email shows that car (photo and name), never a booking's trip.
LISTING_EVENTS = frozenset({'listing_hidden', 'listing_restored'})


def _test_users_q(prefix: str) -> Q:
    q = Q()
    for domain in TEST_DOMAINS:
        q |= Q(**{f'{prefix}email__iendswith': domain})
    return q


class Records:
    """The QA records the samples are filled from (each may be None)."""

    def __init__(self):
        from bookings.models import Booking

        S = Booking.Status
        booked = (Booking.objects.select_related('vehicle__organization__owner', 'user')
                  .filter(_test_users_q('user__'), _test_users_q('vehicle__organization__owner__'),
                          vehicle__images__isnull=False).distinct().order_by('-start_at'))
        self.member = booked.filter(user__is_guest=False, status__in=(S.CONFIRMED, S.IN_PROGRESS)).first() or \
            booked.filter(user__is_guest=False).first()
        self.guest = booked.filter(user__is_guest=True).first()
        self.offer, self.counter = self._offer('buyer'), self._offer('seller')
        self.saved = self._saved()

    def owner_car(self, name: str):
        """A test owner's car with a photo for the hidden / shown-again samples: the catalog's car when QA has it."""
        from assets.models import Vehicle

        cars = (Vehicle.objects.select_related('organization__owner')
                .filter(_test_users_q('organization__owner__'), images__isnull=False).distinct().order_by('id'))
        return cars.filter(name__iexact=name).first() or cars.first()

    @staticmethod
    def _offer(made_by: str):
        """The newest offer of a test buyer on a test seller's listing, made by the buyer or by the seller."""
        try:
            from marketplace.models import Offer

            return (Offer.objects.select_related('listing', 'buyer')
                    .filter(_test_users_q('buyer__'), _test_users_q('listing__organization__owner__'), made_by=made_by)
                    .order_by('-created_at', '-id')
                    .first())
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _saved():
        try:
            from marketplace.models import SavedSearch

            return SavedSearch.objects.select_related('user').filter(_test_users_q('user__')).order_by('-id').first()
        except Exception:  # noqa: BLE001
            return None


def _account_sample(event: str) -> tuple[str, str, str]:
    from accounts import emails as acc

    user = SimpleNamespace(pk='00000000-0000-0000-0000-000000000000', first_name=SAMPLE_NAME, email='sam@example.com')
    if event == 'email_verification':
        subject, body = acc.verification_message(user)
    elif event == 'password_reset':
        subject, body = acc.password_reset_message(user, 'sample', 'sample-token')
    elif event == 'password_changed':
        subject, body = acc.password_changed_message(user)
    else:
        subject, body = acc.account_deleted_message(SAMPLE_NAME)
    return subject, body, build_html(subject, body, footer_reason=FOOTER_ACCOUNT)


def _guest_link_fix(booking):
    """Guest emails link to the guest's private trip page, as in real sending (a fresh link for the QA guest)."""
    base = settings.FRONTEND_BASE_URL.rstrip('/')
    try:
        from bookings.guest import issue_link

        url = f'{base}/trip/{issue_link(booking, proven=True)}'
    except Exception:  # noqa: BLE001
        url = f'{base}/trip'
    return lambda t: re.sub(re.escape(base) + r'/(dashboard|booking)[^\s]*', url, t)


def _context_for(audience: str, event: str, extra: dict, rec: Records):
    """(user, context, link_fix) for one sample: a real record when there is one, else the catalog's values."""
    ctx = dict(extra)
    ctx['first_name'] = SAMPLE_NAME
    if event.startswith('offer_') and rec.offer is not None:
        from marketplace.services import seller_user

        seller = audience == 'Seller'
        offer = (rec.counter or rec.offer) if (audience, event) in COUNTER_EVENTS else rec.offer
        user = seller_user(offer.listing) if seller else offer.buyer
        ctx.update(listing_title=offer.listing.title, listing_id=offer.listing_id, offer_id=offer.id,
                   amount=str(offer.amount), currency=offer.currency, side='seller' if seller else 'buyer',
                   path=f'/dashboard/selling/{offer.listing_id}' if seller else '/dashboard/buying')
        if 'buyer_name' in ctx:
            ctx['buyer_name'] = offer.buyer.first_name or ''
        if event == 'offer_countered':
            ctx['buyer_name'] = offer.buyer.first_name or ''
        if event in ('offer_received', 'offer_countered'):
            ctx['expires_text'] = _offer_deadline(offer)
        return user, ctx, None
    if event in ('offer_received', 'offer_countered'):
        ctx.setdefault('expires_text', 'Jan 2, 2027, 9:00 AM, Mountain time')  # catalog fallback: no real offer
    if event == 'saved_search_match' and rec.saved is not None:
        ctx.update(saved_search_id=rec.saved.pk, name=rec.saved.name or 'your saved search')
        return rec.saved.user, ctx, None
    if event in LISTING_EVENTS:
        car = rec.owner_car(ctx.get('listing_name') or '')
        if car is None:
            return None, ctx, None
        ctx.update(listing_name=car.name, what='car', vehicle_id=car.pk)
        return car.organization.owner, ctx, None
    booking = rec.guest if audience == 'Guest' else rec.member
    if event in NO_BOOKING:
        return None, ctx, None
    if booking is None:
        ctx = sample_context(ctx)
        if audience not in ('Renter', 'Guest') or event not in TOTAL_EVENTS:
            ctx.pop('facts_total', None)
        return None, ctx, None
    ctx.update(booking_id=booking.id, vehicle_name=booking.vehicle.name, currency=booking.currency)
    _real_amounts(ctx, audience, event, booking)
    if audience == 'Admin':
        return SimpleNamespace(pk=None, role='admin'), dict(ctx, admin_path=_admin_path(ctx, booking.id)), None
    owner = booking.vehicle.organization.owner if booking.vehicle.organization else None
    user = owner if audience == 'Owner' else booking.user
    return user, ctx, (_guest_link_fix(booking) if audience == 'Guest' else None)


def _real_amounts(ctx: dict, audience: str, event: str, booking) -> None:
    """Every amount and date in a sample comes from the booking it shows, so the email agrees with its own facts
    box and with the booking page (never the catalog's made-up figures next to a real total). Owner amounts use
    payments/money.py, the same calculation as the payout itself."""
    from datetime import timedelta

    from django.utils import timezone

    from bookings.services import local_time_text
    from payments.money import booking_split, q
    from payments.services import hold_text

    split = booking_split(booking)
    total = str(booking.total_amount)
    deposit = q(booking.deposit_amount)
    if event == 'booking_created':
        ctx['charge_note'] = hold_text(booking)
        ctx.pop('charge_note_text', None)
    if (event.startswith(('deposit_', 'owner_deposit')) or event == 'claim_money_sent') and 'amount' in ctx:
        ctx['amount'] = str(deposit or ctx['amount'])
    elif audience == 'Owner' and 'amount' in ctx:
        ctx['amount'] = str(split['owner_share'])
    elif 'amount' in ctx:
        ctx['amount'] = total
    if 'refund_amount' in ctx:
        ctx['refund_amount'] = str(booking.refund_amount) if booking.refund_amount else total
    if 'claim_amount' in ctx:
        # A claim for the whole deposit, approved in full: what is asked, what can be taken and what was taken
        # agree with each other and with the booking's deposit.
        if deposit > 0:
            ctx['claim_amount'] = str(deposit)
            if 'takeable' in ctx:
                ctx['takeable'] = str(deposit)
            if 'capture_amount' in ctx:
                ctx['capture_amount'] = str(deposit)
                ctx['decision'] = 'approved'
                ctx['deposit_all_taken'] = True
        else:
            if 'takeable' in ctx:
                ctx['takeable'] = '0'
            if 'capture_amount' in ctx:
                ctx['capture_amount'] = '0'
                ctx['decision'] = 'rejected'
    if event == 'admin_alert' and ctx.get('subject') == 'Damage claim opened' and deposit > 0:
        # The same claim as the renter and owner samples: the whole deposit, worded as the real alert.
        from notifications.emails import money_text

        hours = getattr(settings, 'CLAIM_ANSWER_HOURS', 48)
        whole = money_text(booking.currency, deposit)
        ctx['body'] = (f'The owner opened a damage claim of {whole}; up to {whole} can be taken from the deposit. The '
                       f'renter has {hours} hours to answer. The deposit release and the payout wait.')
    if 'answer_due_text' in ctx:
        due = timezone.now() + timedelta(hours=getattr(settings, 'CLAIM_ANSWER_HOURS', 48))
        ctx['answer_due_text'] = local_time_text(booking.vehicle, due)
    # The answer or payment deadline: the booking's own, else a day before pickup; never left empty.
    moment = booking.expires_at or (booking.start_at - timedelta(hours=24))
    ctx['deadline'] = local_time_text(booking.vehicle, moment)
    ctx.setdefault('payout_hours', getattr(settings, 'PAYOUT_DELAY_HOURS', 24))


def _offer_deadline(offer) -> str:
    """When the reader must answer, in the car's own time with the zone named. A sample may be filled from an offer
    that is no longer open: it then shows a fresh deadline, as a new offer would have."""
    from datetime import timedelta
    from types import SimpleNamespace

    from django.utils import timezone

    from bookings.services import local_time_text

    from .facts import listing_timezone

    due = offer.expires_at
    if due is None or due <= timezone.now():
        due = timezone.now() + timedelta(hours=getattr(settings, 'OFFER_EXPIRY_HOURS', 48))
    return local_time_text(SimpleNamespace(timezone=listing_timezone(offer.listing)), due)


def _admin_path(ctx: dict, booking_id: int) -> str:
    from .services import admin_path

    return admin_path(ctx.get('subject', ''), {'booking_id': booking_id})


def build_samples(prefix: str = 'QA2') -> list[dict]:
    rec = Records()
    out = []
    total = len(CATALOG)
    for number, (audience, event, status, _trigger, extra) in enumerate(CATALOG, start=1):
        headers = {}
        if event in ACCOUNT_EVENTS:
            subject, text, html = _account_sample(event)
        else:
            user, ctx, fix = _context_for(audience, event, extra, rec)
            parts = compose_parts(event, ctx, user=user, link_fix=fix, enrich_facts=user is not None)
            subject, text, html, headers = parts['subject'], parts['text'], parts['html'], parts['headers']
        out.append({'number': number, 'total': total, 'audience': audience, 'event': event, 'status': status,
                    'subject': f'[{prefix} {number:02d}/{total}] {subject}', 'text': text, 'html': html,
                    'headers': headers})
    return out


def send_sample(sample: dict, to: str) -> None:
    message = EmailMultiAlternatives(sample['subject'], sample['text'], settings.DEFAULT_FROM_EMAIL, [to],
                                     headers=sample.get('headers') or {})
    message.attach_alternative(sample['html'], 'text/html')
    message.send(fail_silently=False)
