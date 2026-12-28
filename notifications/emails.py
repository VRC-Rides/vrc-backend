"""
Plain-text email content for each transactional event.

Each builder returns (subject, body). Kept as simple functions (not template
files) so there's no template-dir wiring; swap to HTML templates later if you
want richer emails.
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings

MONEY_KEYS = ('amount', 'total_amount', 'refund_amount', 'claim_amount', 'capture_amount')
DATE_KEYS = ('start_date', 'end_date')
_ISO_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')


def money_text(currency: str, amount) -> str:
    """"$450.00", "CA$450.00" (the same as the website); other currencies keep their code."""
    try:
        value = Decimal(str(amount)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return str(amount)
    code = (currency or 'USD').upper()
    sign = '-' if value < 0 else ''
    figure = f'{abs(value):,.2f}'
    prefix = {'USD': '$', 'CAD': 'CA$'}.get(code)
    return f'{sign}{prefix}{figure}' if prefix else f'{sign}{code} {figure}'


def day_text(value) -> str:
    """"Mar 8, 2026" from a date or an ISO date string; anything else is returned as it is."""
    if isinstance(value, str) and _ISO_DAY.match(value):
        value = date.fromisoformat(value)
    if isinstance(value, date):
        return f'{_MONTHS[value.month - 1]} {value.day}, {value.year}'
    return value


def prepare(ctx: dict) -> dict:
    """Display values for a stored context: money with its currency symbol, dates as words.
    Safe to run twice."""
    out = dict(ctx)
    currency = out.get('currency') or 'USD'
    for key in MONEY_KEYS:
        value = out.get(key)
        if value not in (None, '') and not str(value).startswith(('$', 'CA$')) and re.match(r'^-?[\d.,]+$', str(value)):
            out[key] = money_text(currency, str(value).replace(',', ''))
    for key in DATE_KEYS:
        if key in out:
            out[key] = day_text(out[key])
    return out


def _frontend(path: str) -> str:
    base = getattr(settings, "FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")
    return f"{base}{path}"


def _greeting(ctx: dict) -> str:
    name = ctx.get("first_name") or ""
    return f"Hi {name}," if name else "Hi,"


def booking_created(ctx: dict) -> tuple[str, str]:
    subject = f"Your VRC Rides booking #{ctx['booking_id']}: add your card"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We're keeping the {ctx.get('vehicle_name', 'car')} for you for "
        f"{ctx.get('start_date')} to {ctx.get('end_date')}.\n\n"
        f"The total is {ctx.get('total_amount')}. Add your card within {settings.BOOKING_PAYMENT_WINDOW_MINUTES} "
        f"minutes: we hold the total on it and charge it only when your booking is approved. "
        f"After that the dates are released so others can book.\n\n"
        f"{_frontend('/booking/payment?bookingId=' + str(ctx['booking_id']))}\n\n"
        f"VRC Rides"
    )
    return subject, body


# Never promise cover: a personal or owner's policy may not cover a rental (2026-12-27).
INSURANCE_NOTE = ("Before you drive, check with the insurer that the policy covers this rental: "
                  "many policies may not cover renting or lending a car. VRC Rides does not provide insurance.")


def payment_succeeded(ctx: dict) -> tuple[str, str]:
    subject = f"Booking #{ctx['booking_id']} is confirmed"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"Your booking #{ctx['booking_id']} is approved and confirmed. We charged the {ctx.get('amount')} "
        f"held on your card.\n\n"
        f"{INSURANCE_NOTE}\n\n"
        f"{_frontend('/dashboard/bookings/' + str(ctx['booking_id']))}\n\n"
        f"VRC Rides"
    )
    return subject, body


def payment_failed(ctx: dict) -> tuple[str, str]:
    subject = f"Payment for booking #{ctx['booking_id']} could not be completed"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"Your card was declined for booking #{ctx['booking_id']}. Nothing was charged.\n\n"
        f"The dates are kept for you for a few more minutes, so you can try another card.\n\n"
        f"{_frontend('/booking/payment?bookingId=' + str(ctx['booking_id']))}\n\n"
        f"VRC Rides"
    )
    return subject, body


def booking_cancelled(ctx: dict) -> tuple[str, str]:
    """To the renter. Says who canceled and what comes back, since a cancellation refund has no email of its own."""
    who = {'renter': 'You canceled', 'owner': 'The owner canceled', 'admin': 'VRC Rides support canceled'}.get(
        ctx.get('cancelled_by') or '', 'Booking canceled')
    subject = f"Booking #{ctx['booking_id']} canceled"
    dates = f" ({ctx.get('start_date')} to {ctx.get('end_date')})" if ctx.get('start_date') else ''
    vehicle = f" for {ctx['vehicle_name']}" if ctx.get('vehicle_name') else ''
    lines = [f"{who} booking #{ctx['booking_id']}{vehicle}{dates}"
             f"{' because payment was not completed in time' if ctx.get('reason') == 'expired' else ''}."]
    reason = ctx.get('reason')
    if reason and reason not in ('expired', 'cancelled'):
        lines.append(f'Reason given: {reason}')
    refund = ctx.get('refund_amount')
    if refund and _positive(refund):
        lines.append(f"Refund: {refund} to your original payment method. It may take a few business days "
                     f"to appear on your statement.")
    elif ctx.get('was_paid'):
        lines.append('No refund applies under the cancellation policy for this booking.')
    body = (
        f"{_greeting(ctx)}\n\n" + "\n\n".join(lines) + "\n\n"
        f"You can browse and book again any time.\n\n{_frontend('/vehicles')}\n\n"
        f"VRC Rides"
    )
    return subject, body


def _positive(value) -> bool:
    try:
        return Decimal(re.sub(r'[^\d.\-]', '', str(value)) or '0') > 0
    except InvalidOperation:
        return False


def refund_issued(ctx: dict) -> tuple[str, str]:
    subject = f"Refund issued for booking #{ctx['booking_id']}"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"A refund of {ctx.get('amount')} has been issued for "
        f"booking #{ctx['booking_id']}. It may take a few business days to appear on your "
        f"statement.\n\n"
        f"VRC Rides"
    )
    return subject, body


def kyc_approved(ctx: dict) -> tuple[str, str]:
    subject = "You're verified. You can now list cars"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"Your identity has been verified. You can now add cars and rent them out. "
        f"Set up payouts too, so you can get paid.\n\n"
        f"{_frontend('/dashboard/my-cars/new')}\n\n"
        f"VRC Rides"
    )
    return subject, body


def kyc_denied(ctx: dict) -> tuple[str, str]:
    subject = "Update on your identity verification"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We weren't able to verify your identity with the document provided. "
        f"Please contact support to resubmit.\n\n"
        f"VRC Rides"
    )
    return subject, body


# event key -> builder
BUILDERS = {
    "booking_created": booking_created,
    "payment_succeeded": payment_succeeded,
    "payment_failed": payment_failed,
    "booking_cancelled": booking_cancelled,
    "refund_issued": refund_issued,
    "kyc_approved": kyc_approved,
    "kyc_denied": kyc_denied,
}


# Simple events: event -> (subject, body, link path). Values are str.format'ed
# with the context; missing keys render as blank.
SIMPLE = {
    "booking_requested": ("Request sent for {vehicle_name}", "Your request for {start_date} to {end_date} was sent to the owner. They have {request_hours} hours to answer. You pay only after they accept.", "/dashboard/bookings/{booking_id}"),
    "owner_booking_request": ("New booking request: {vehicle_name}", "You have a request for {start_date} to {end_date}. The renter's card is held. Accept or decline by {deadline}, or it expires and the hold is released.", "/dashboard/bookings/{booking_id}"),
    "booking_accepted": ("Request accepted: pay within {payment_minutes} minutes", "The owner accepted your request for {vehicle_name}. Complete payment within {payment_minutes} minutes to confirm.", "/booking/payment?bookingId={booking_id}"),
    "booking_declined": ("Booking not approved: {vehicle_name}", "Your booking for {vehicle_name} ({start_date} to {end_date}) was not approved.{reason_line} You were not charged: the hold on your card is released (your bank may take a few days to show it).", "/vehicles"),
    "booking_expired": ("Booking expired: {vehicle_name}", "Your booking for {vehicle_name} expired before it was confirmed. If you did not pay, you were not charged.", "/vehicles"),
    "guest_trip_link": ("Your trip link: {vehicle_name}", "Here is the private link to your trip with {vehicle_name} ({start_date} to {end_date}). Use it to see the booking, message the owner, add documents, check in or cancel. Keep it private: anyone with the link can open this trip. Older links no longer work.", "/dashboard/bookings/{booking_id}"),
    "guest_keep_trip": ("Keep your VRC Rides trips", "{keep_text}", "/dashboard/bookings/{booking_id}"),
    "booking_held": ("Card held: booking #{booking_id} waits for approval", "We hold {amount} on your card for {vehicle_name}, {start_date} to {end_date}. You are charged only when your booking is approved. We are waiting for {waiting_for}, by {deadline}. If it is not approved by then, the hold is released and nothing is charged.", "/dashboard/bookings/{booking_id}"),
    "booking_owner_approved": ("The owner approved booking #{booking_id}", "The owner approved your booking for {vehicle_name}. We charge the held amount once your documents are approved.", "/dashboard/bookings/{booking_id}"),
    "booking_hold_expired": ("Booking not approved in time: {vehicle_name}", "Your booking for {vehicle_name} ({start_date} to {end_date}) was not approved in time. You were not charged: the hold on your card is released (your bank may take a few days to show it).", "/vehicles"),
    "owner_booking_held": ("New booking: {vehicle_name}", "A renter booked {vehicle_name} for {start_date} to {end_date} and the card is held. It is confirmed once their documents are approved (by {deadline}).", "/dashboard/bookings/{booking_id}"),
    "owner_booking_expired": ("Booking request expired: {vehicle_name}", "The booking for {vehicle_name} ({start_date} to {end_date}) was not approved in time, so the renter's card hold was released and the dates are free again.", "/dashboard/bookings/{booking_id}"),
    "owner_booking_confirmed": ("Booking #{booking_id} confirmed", "A renter paid for booking #{booking_id}: {vehicle_name}, {start_date} to {end_date}. Your payout of {amount} will be sent {payout_hours} hours after the trip ends.", "/dashboard/bookings/{booking_id}"),
    "owner_booking_cancelled": ("Booking #{booking_id} canceled", "{cancelled_by_text} booking #{booking_id} for {vehicle_name} ({start_date} to {end_date}).{reason_line}", "/dashboard/bookings/{booking_id}"),
    "payout_sent": ("Payout sent: {amount}", "We sent {amount} for booking #{booking_id} to your Stripe account.", "/dashboard/payouts"),
    "owner_payout_failed": ("Your bank payout failed", "Stripe could not pay out to your bank: {reason}. Update your details in Stripe.", "/dashboard/payouts"),
    "deposit_declined": ("Your deposit hold was declined", "We could not place the {amount} security deposit hold for booking #{booking_id}. Please contact the owner or support before pickup.", "/dashboard/bookings/{booking_id}"),
    "owner_transfer_reversed": ("Payout reversed after a lost dispute", "The renter's bank ruled against booking #{booking_id} in a card dispute, so {amount} was taken back from your payout. Contact support if you have questions.", "/dashboard/bookings/{booking_id}"),
    "owner_deposit_declined": ("Renter's deposit hold was declined", "The security deposit hold for booking #{booking_id} was declined or could not be renewed. Our team has been alerted and will contact you; before pickup you may cancel with a full refund to the renter.", "/dashboard/bookings/{booking_id}"),
    "admin_alert": ("[Admin] {subject}", "{body}", "/admin"),
    "verification_submitted": ("We received your documents", "Thanks. An admin will review your {kind} documents soon.", "/dashboard/identity"),
    "verification_approved": ("You're approved", "Your {kind} verification was approved.", "/dashboard/identity"),
    "verification_rejected": ("Please resubmit your documents", "Your {kind} verification was not approved: {reason}. You can upload new documents and resubmit.", "/dashboard/identity"),
    "new_message": ("New message from {sender}", "{sender} wrote:\n\n\"{preview}\"", "/dashboard/messages/{conversation_id}"),
    "offer_received": ("New offer on {listing_title}", "{buyer_name} offered {amount}.{message_line}", "/dashboard/selling/{listing_id}"),
    "offer_countered": ("Counter-offer on {listing_title}", "{from_party} countered with {amount}.{message_line}", "{path}"),
    "offer_accepted_buyer": ("Offer accepted: {listing_title}", "Your offer of {amount} was accepted. You can now see the seller's contact details. VRC Rides does not handle payment, escrow or title transfer: you and the seller complete the sale directly.", "/dashboard/buying"),
    "offer_accepted_seller": ("You accepted an offer: {listing_title}", "You accepted {amount}. The listing is now under offer and you can see the buyer's contact details. VRC Rides does not handle payment, escrow or title transfer: you and the buyer complete the sale directly.", "/dashboard/selling/{listing_id}"),
    "offer_closed": ("Offer closed: {listing_title}", "Your offer was closed: {reason}", "/dashboard/buying"),
    "offer_cancelled": ("Deal canceled: {listing_title}", "The seller marked the accepted deal as not going ahead.", "/dashboard/buying"),
    "offer_expired": ("Offer expired: {listing_title}", "Your offer on {listing_title} expired without a response.", "{path}"),
    "offer_declined": ("Offer declined: {listing_title}", "{declined_text}", "{path}"),
    "saved_search_match": ("New cars match your saved search", "{count_text} \"{name}\".", "{path}"),
    "damage_claim_opened": ("Damage claim opened for booking #{booking_id}", "The owner opened a damage claim of {claim_amount}: {description}\n\nThe deposit release is paused while an admin reviews it. You can answer by messaging the owner or contacting support.", "/dashboard/bookings/{booking_id}"),
    "damage_claim_decided_owner": ("Damage claim decided: booking #{booking_id}", "An admin {decision_text} your damage claim of {claim_amount}.{capture_line}{note_line}", "/dashboard/bookings/{booking_id}"),
    "damage_claim_decided_renter": ("Damage claim decided: booking #{booking_id}", "An admin {decision_text} the owner's damage claim of {claim_amount} for booking #{booking_id}.{capture_line}{note_line}", "/dashboard/bookings/{booking_id}"),
    "trip_reminder": ("Your trip starts soon: {vehicle_name}", "Your trip with {vehicle_name} starts {start_date}. Check the pickup details and bring your license.", "/dashboard/bookings/{booking_id}"),
    "owner_trip_reminder": ("Trip tomorrow: {vehicle_name}", "Booking #{booking_id} for {vehicle_name} starts {start_date}. Get the car ready for check-in.", "/dashboard/bookings/{booking_id}"),
    "review_received": ("You received a review", "You received a {rating}-star review for booking #{booking_id}.", "/dashboard"),
    "insurance_rejected": ("Insurance proof not accepted", "Your insurance proof for booking #{booking_id} was not accepted: {reason}.{hold_line}", "/dashboard/bookings/{booking_id}"),
    "insurance_verified": ("Insurance accepted", "Your insurance proof for booking #{booking_id} was accepted.\n\n" + INSURANCE_NOTE, "/dashboard/bookings/{booking_id}"),
    "welcome": ("Welcome to VRC Rides", "Your email address is confirmed. You can now book cars, list your own, make offers and message owners.", "/vehicles"),
    "check_in_done": ("Check-in recorded: {vehicle_name}", "{who} recorded the check-in for booking #{booking_id} ({vehicle_name}): mileage {mileage}. You can see the notes and photos on the booking.", "/dashboard/bookings/{booking_id}"),
    "return_done": ("Return recorded: {vehicle_name}", "{return_line}", "/dashboard/bookings/{booking_id}"),
    "deposit_held": ("Security deposit held: {amount}", "We placed a hold of {amount} on your card for the security deposit on booking #{booking_id}. It is not a charge. We release it after the trip unless the owner opens a damage claim.", "/dashboard/bookings/{booking_id}"),
    "deposit_released": ("Security deposit released: {amount}", "We released the {amount} security deposit hold on your card for booking #{booking_id}. Your bank may take a few days to show it.", "/dashboard/bookings/{booking_id}"),
    "insurance_received": ("We received your insurance proof", "Thanks. An admin will review the insurance proof for booking #{booking_id}. We will email you when it is accepted or if we need a new document.", "/dashboard/bookings/{booking_id}"),
    "account_deletion_requested": ("We received your request to delete your account", "We will delete your VRC Rides account and personal data once any open bookings, offers and payouts are settled. If you did not ask for this, contact vrcrides@gmail.com.", ""),
}


def _with_lines(ctx: dict) -> dict:
    """Optional sentences, blank when their data is missing."""
    out = dict(ctx)
    out['reason_line'] = f" Reason: {ctx['reason']}" if ctx.get('reason') and ctx.get('reason') != 'cancelled' else ''
    out.setdefault('buyer_name', 'A buyer')
    out['buyer_name'] = out['buyer_name'] or 'A buyer'
    out['from_party'] = ctx.get('from_party') or 'The other party'
    out['message_line'] = f" Message: {ctx['message']}" if ctx.get('message') else ''
    out['request_hours'] = settings.BOOKING_REQUEST_EXPIRY_HOURS
    out['payment_minutes'] = settings.BOOKING_PAYMENT_WINDOW_MINUTES
    out['payout_hours'] = settings.PAYOUT_DELAY_HOURS
    count = ctx.get('count')
    out['count_text'] = f"{count} new car matches" if str(count) == '1' else f"{count} new cars match"
    out['note_line'] = f" Admin note: {ctx['note']}" if ctx.get('note') else ''
    out['keep_text'] = ("You already have a VRC Rides account with this email. Log in to it, then open the link below "
                        "and choose Add to my account: the trip will be added to your account."
                        if ctx.get('has_account') else
                        "Open the link below and choose Add a password. Your trip is then kept in your new account.")
    out['hold_line'] = (" The booking was not approved, so the hold on your card is released and nothing was charged."
                        if ctx.get('hold_released') else " Upload a new document on the booking page.")
    who = ctx.get('cancelled_by')
    out['cancelled_by_text'] = {'renter': 'The renter canceled', 'owner': 'You canceled', 'admin': 'VRC Rides support canceled'}.get(
        who or '', 'Canceled:')
    out['who'] = {'renter': 'The renter', 'owner': 'The owner'}.get(ctx.get('by') or '', 'The other party')
    out['return_line'] = (
        f"The owner confirmed the return of {ctx.get('vehicle_name', 'the car')}, so booking #{ctx.get('booking_id')} is complete. "
        f"Any security deposit hold is released unless the owner opens a damage claim."
        if ctx.get('by') == 'owner' else
        f"The renter recorded the return of {ctx.get('vehicle_name', 'the car')} for booking #{ctx.get('booking_id')}. "
        f"Open the booking to check the car and confirm the return.")
    out['decision_text'] = 'approved' if ctx.get('decision') == 'approved' else 'did not approve'
    capture = ctx.get('capture_amount')
    out['capture_line'] = f" {capture} will be taken from the deposit." if ctx.get('decision') == 'approved' and capture and _positive(capture) else (
        ' Nothing is taken from the deposit.' if ctx.get('decision') else '')
    return out


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def render(event: str, ctx: dict) -> tuple[str, str]:
    ctx = _with_lines(prepare(ctx))
    builder = BUILDERS.get(event)
    if builder:
        return builder(ctx)
    if event in SIMPLE:
        subject, body, path = SIMPLE[event]
        safe = _SafeDict({k: v for k, v in ctx.items()})
        target = path.format_map(safe)
        link = "" if not target else (target if target.startswith('http') else _frontend(target))
        text = f"{_greeting(ctx)}\n\n{body.format_map(safe)}\n\n" + (f"{link}\n\n" if link else "") + "VRC Rides"
        return subject.format_map(safe), text
    raise ValueError(f"Unknown notification event: {event}")


# ---------------------------------------------------------------------------
# Facts block: the car, the times, the amount and (only when allowed) the address.
# ---------------------------------------------------------------------------
# Events whose recipient may be given the exact pickup address. notifications.facts adds the address only when the
# booking is also confirmed or in progress and the recipient is its renter or owner.
# The trip total is shown only where it was or will be charged; a canceled, declined, expired or refunded trip
# shows its own amount (refund, nothing charged) in the text instead.
TOTAL_EVENTS = frozenset({'guest_trip_link', 'guest_keep_trip', 'booking_created', 'booking_held',
                          'booking_owner_approved', 'booking_accepted', 'payment_succeeded', 'trip_reminder'})
ADDRESS_EVENTS = frozenset({'payment_succeeded', 'trip_reminder', 'owner_trip_reminder', 'owner_booking_confirmed',
                            'check_in_done'})


def facts_from_context(ctx: dict) -> dict | None:
    """What the email's facts block shows, from the context. None when the email has no car or times to show."""
    if not (ctx.get('pickup_text') or ctx.get('return_text')):
        return None
    rows = []
    if ctx.get('pickup_text'):
        rows.append(('Pickup', ctx['pickup_text']))
    if ctx.get('return_text'):
        rows.append(('Return', ctx['return_text']))
    if ctx.get('facts_total'):
        rows.append(('Total', ctx['facts_total']))
    if ctx.get('address'):
        rows.append(('Pickup address', ctx['address']))
    if ctx.get('pickup_notes'):
        rows.append(('Pickup notes', ctx['pickup_notes']))
    return {'image': ctx.get('vehicle_image') or '', 'title': ctx.get('vehicle_name') or '', 'rows': rows}


def facts_text(facts: dict) -> str:
    lines = [facts['title']] if facts.get('title') else []
    lines += [f'{label}: {value}' for label, value in facts['rows']]
    return '\n'.join(lines)


def insert_facts_text(body: str, facts: dict | None) -> str:
    """Put the facts in the plain-text part, just before the paragraph with the main link (or the sign-off)."""
    if not facts:
        return body
    paragraphs = body.strip().split('\n\n')
    at = len(paragraphs) - 1 if paragraphs and paragraphs[-1].strip().endswith('VRC Rides') else len(paragraphs)
    for i, p in enumerate(paragraphs):
        if p.strip().startswith(('http://', 'https://')):
            at = i
    paragraphs.insert(at, facts_text(facts))
    return '\n\n'.join(paragraphs)
