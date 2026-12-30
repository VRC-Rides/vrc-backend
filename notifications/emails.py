"""
Plain-text content for each email: render(event, ctx) -> (subject, body).

The plain text is the source of truth; html_email turns it into the shared layout. Rules the texts follow (and
tests_email_quality checks):

- Subjects name the car and the dates ("Confirmed: 1977 Chevrolet Corvette, Mar 12 to 15"). The booking number is
  only a small line in the details box.
- Dates, times, the total and the address are in the details box, never repeated in the sentences.
- Customers read "our team" or "VRC Rides", never "an admin".
- Text other people typed (a reason, a note) is turned into one sentence: one full stop, never two.
- Whole amounts have no ".00", as on the website.
"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings

MONEY_KEYS = ('amount', 'total_amount', 'refund_amount', 'claim_amount', 'capture_amount', 'asking_price',
              'offer_amount', 'takeable')
DATE_KEYS = ('start_date', 'end_date')
_ISO_DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
SUPPORT = 'vrcrides@gmail.com'


def money_text(currency: str, amount) -> str:
    """"$450", "$612.40", "CA$450" (the same as the website); other currencies keep their code."""
    try:
        value = Decimal(str(amount)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return str(amount)
    code = (currency or 'USD').upper()
    sign = '-' if value < 0 else ''
    figure = f'{abs(value):,.0f}' if value == value.to_integral_value() else f'{abs(value):,.2f}'
    prefix = {'USD': '$', 'CAD': 'CA$'}.get(code)
    return f'{sign}{prefix}{figure}' if prefix else f'{sign}{code} {figure}'


def day_text(value) -> str:
    """"Mar 8, 2026" from a date or an ISO date string; anything else is returned as it is."""
    if isinstance(value, str) and _ISO_DAY.match(value):
        value = date.fromisoformat(value)
    if isinstance(value, date):
        return f'{_MONTHS[value.month - 1]} {value.day}, {value.year}'
    return value


def range_text(start, end, *, today: date | None = None) -> str:
    """"Mar 12 to 15", "Mar 30 to Apr 2", "Dec 30, 2027 to Jan 2, 2028" (a year only when it is not this year or
    the trip crosses a year). '' when the dates are missing or not ISO days."""
    if isinstance(start, str) and _ISO_DAY.match(start):
        start = date.fromisoformat(start)
    if isinstance(end, str) and _ISO_DAY.match(end):
        end = date.fromisoformat(end)
    if not (isinstance(start, date) and isinstance(end, date)):
        return ''
    today = today or date.today()
    s = f'{_MONTHS[start.month - 1]} {start.day}'
    if start.year != end.year:
        return f'{s}, {start.year} to {_MONTHS[end.month - 1]} {end.day}, {end.year}'
    tail = f', {start.year}' if start.year != today.year else ''
    if start == end:
        return f'{s}{tail}'
    if start.month == end.month:
        return f'{s} to {end.day}{tail}'
    return f'{s} to {_MONTHS[end.month - 1]} {end.day}{tail}'


def sentence(text) -> str:
    """Text someone typed, as one sentence: trimmed, first letter capital, one closing mark ("." unless it already
    ends with "?" or "!"). '' for empty text."""
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    text = re.sub(r'[.\s]+$', '', text) if not text.endswith(('?', '!')) else text
    if not text:
        return ''
    text = text[0].upper() + text[1:]
    return text if text.endswith(('?', '!')) else f'{text}.'


def clause(text) -> str:
    """Text someone typed, to finish a sentence after a colon: trimmed, no closing full stop, first letter low."""
    text = re.sub(r'\s+', ' ', str(text or '')).strip().rstrip('.').strip()
    if len(text) > 1 and text[0].isupper() and not text[1].isupper():
        text = text[0].lower() + text[1:]
    return text


def mileage_text(value, unit: str = 'mi') -> str:
    """"48,210 miles" or "77,580 km" (Canadian cars use km)."""
    try:
        number = int(Decimal(str(value)))
    except (InvalidOperation, ValueError, TypeError):
        return ''
    return f"{number:,} {'km' if unit == 'km' else 'miles'}"


def prepare(ctx: dict) -> dict:
    """Display values for a stored context: money with its currency symbol, dates as words, the short date range.
    Safe to run twice."""
    out = dict(ctx)
    currency = out.get('currency') or 'USD'
    for key in MONEY_KEYS:
        value = out.get(key)
        if value not in (None, '') and not str(value).startswith(('$', 'CA$')) and re.match(r'^-?[\d.,]+$', str(value)):
            out[key] = money_text(currency, str(value).replace(',', ''))
    if not out.get('range'):
        out['range'] = range_text(out.get('start_date'), out.get('end_date'))
    for key in DATE_KEYS:
        if key in out:
            out[key] = day_text(out[key])
    return out


def _frontend(path: str) -> str:
    base = getattr(settings, "FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")
    return f"{base}{path}"


def _greeting(ctx: dict) -> str:
    name = (ctx.get("first_name") or "").strip()
    return f"Hi {name}," if name else "Hi,"


def _positive(value) -> bool:
    try:
        return Decimal(re.sub(r'[^\d.\-]', '', str(value)) or '0') > 0
    except InvalidOperation:
        return False


# Never promise cover: a personal or owner's policy may not cover a rental (2026-12-27).
INSURANCE_NOTE = ("Before you drive, check with the insurer that the policy covers this rental: "
                  "some policies do not cover renting or lending a car. VRC Rides does not provide insurance.")

# Who canceled, as the renter and the owner read it.
_CANCELED_RENTER = {'renter': 'You canceled this trip', 'owner': 'The owner canceled this trip',
                    'admin': 'Our team canceled this trip'}
_CANCELED_OWNER = {'renter': 'The renter canceled this trip', 'owner': 'You canceled this trip',
                   'admin': 'Our team canceled this trip'}

# What the verification was about, as a thing that can be "approved".
_KIND = {"driver's license": "driver's license", 'owner verification': 'owner verification',
         'identity': 'identity check'}


def _kind(ctx) -> str:
    return _KIND.get(ctx.get('kind') or '', ctx.get('kind') or 'documents')


# Reasons the system records for itself; the email already says what happened, so they are not repeated.
SYSTEM_REASONS = frozenset({'cancelled', 'canceled', 'expired', 'declined', 'declined by the owner',
                            'not approved in time', 'card hold expired at the bank', 'payment succeeded'})


def _reason_line(ctx, key='reason', label='Reason') -> str:
    value = ctx.get(key)
    if not value or str(value).strip().lower().rstrip('.') in SYSTEM_REASONS:
        return ''
    return f' {label}: {clause(value)}.' if clause(value) else ''


def payment_succeeded(ctx: dict) -> tuple[str, str]:
    charged = (f"We charged the {ctx.get('amount')} held on your card." if ctx.get('was_held')
               else f"We charged {ctx.get('amount')}.")
    where = ' The pickup address and notes are below.' if ctx.get('address') else ''
    body = (f"{_greeting(ctx)}\n\nYour booking is confirmed. {charged}{where}\n\n{INSURANCE_NOTE}\n\n"
            f"{_frontend('/dashboard/bookings/' + str(ctx['booking_id']))}\n\nVRC Rides")
    return f"Confirmed: {ctx['car_when']}", body


def booking_cancelled(ctx: dict) -> tuple[str, str]:
    """To the renter. Says who canceled and what comes back, since a cancellation refund has no email of its own."""
    who = _CANCELED_RENTER.get(ctx.get('cancelled_by') or '', 'This trip was canceled')
    late = ' because payment was not completed in time' if ctx.get('reason') == 'expired' else ''
    lines = [f'{who}{late}.{_reason_line(ctx)}']
    refund = ctx.get('refund_amount')
    if refund and _positive(refund):
        lines.append(f"Refund: {refund} to your original payment method. It may take a few business days "
                     f"to appear on your statement.")
    elif ctx.get('was_paid'):
        lines.append('No refund applies under the cancellation policy for this booking.')
    if ctx.get('cars'):
        lines.append('These cars are free on the same dates.')
    body = (f"{_greeting(ctx)}\n\n" + "\n\n".join(lines) + f"\n\n{ctx['alternatives_link']}\n\nVRC Rides")
    return f"Canceled: {ctx['car_when']}", body


BUILDERS = {
    "payment_succeeded": payment_succeeded,
    "booking_cancelled": booking_cancelled,
}

_BOOKING = "/dashboard/bookings/{booking_id}"
_PAY = "/booking/payment?bookingId={booking_id}"
_OTHER_CARS = "{alternatives_path}"

# event -> (subject, body, link path). Values are str.format'ed with the context; missing keys render as blank.
SIMPLE = {
    # Renter: booking
    "booking_created": ("Add your card: {car_when}", "We are keeping the {vehicle_name} for you. Add your card within {payment_minutes} minutes to keep these dates; after that they are released so others can book.\n\n{charge_note_text}", _PAY),
    "booking_held": ("Card held: {car_when}", "We hold {amount} on your card. You are charged only after {waiting_for}. If that is not done by {deadline}, the hold is released and nothing is charged.", _BOOKING),
    "booking_owner_approved": ("Owner approved: {car_when}", "The owner approved your booking. We charge the amount held on your card once your documents are approved.", _BOOKING),
    "booking_accepted": ("Request accepted: {car_when}", "The owner accepted your request. Pay within {payment_minutes} minutes to confirm the booking; after that the dates are released.", _PAY),
    "payment_failed": ("Card declined: {car_when}", "Your card was declined, so nothing was charged. The dates are kept for you for a few more minutes: try another card.", _PAY),
    "booking_declined": ("Not approved: {car_when}", "{declined_by} did not approve this booking.{reason_line} You were not charged: the hold on your card is released (your bank may take a few days to show it).{cars_line}", _OTHER_CARS),
    "booking_hold_expired": ("Not confirmed in time: {car_when}", "This booking was not confirmed in time. You were not charged: the hold on your card is released (your bank may take a few days to show it).{cars_line}", _OTHER_CARS),
    "booking_expired": ("Booking expired: {car_when}", "The time to pay ran out before this booking was confirmed, so the dates were released. You were not charged.{cars_line}", _OTHER_CARS),
    "refund_issued": ("Refund issued: {car_when}", "We issued a refund of {amount} to your original payment method. It may take a few business days to appear on your statement.", _BOOKING),
    "guest_trip_link": ("Your trip link: {car_when}", "Here is the private link to your trip. Use it to see the booking, message the owner, add documents, check in or cancel. Keep it private: anyone with the link can open this trip. Older links no longer work.", _BOOKING),
    "guest_keep_trip": ("Keep your VRC Rides trips in one place", "{keep_text}", _BOOKING),
    "trip_reminder": ("Trip starts soon: {car_when}", "Your trip starts soon. The pickup time, address and notes are below. Bring your driver's license.", _BOOKING),
    "check_in_done": ("Pickup to confirm: {car_when}", "{who} recorded the pickup{mileage_line}. Open the booking to check the photos and confirm the pickup, or record your own. The trip starts when both of you have done this.", _BOOKING),
    "return_done": ("Return to confirm: {car_when}", "{who} recorded the return{mileage_line}. Open the booking to check the photos and confirm the return, or record your own. The trip ends when both of you have done this.", _BOOKING),
    "pickup_reminder": ("Confirm the pickup: {car_when}", "{reminder_line} The trip starts only when both of you have recorded or confirmed the pickup. If something is wrong, write to " + SUPPORT + ".", _BOOKING),
    "return_reminder": ("Confirm the return: {car_when}", "{return_reminder_line} The trip ends only when both of you have recorded or confirmed the return. If something is wrong, write to " + SUPPORT + ".", _BOOKING),
    "deposit_held": ("Deposit held: {car_when}", "We placed a hold of {amount} on your card for the security deposit. It is not a charge. We release it after the trip unless the owner opens a damage claim.", _BOOKING),
    "deposit_released": ("Deposit released: {car_when}", "We released the {amount} security deposit hold on your card. Your bank may take a few days to show it.", _BOOKING),
    "deposit_declined": ("Add another card for the deposit: {car_when}", "We could not place the {amount} security deposit hold on your card. Add another card on the booking page before pickup: the trip cannot start without the deposit hold. Questions? Write to " + SUPPORT + ".", _BOOKING),
    "damage_claim_opened": ("Damage claim: {car_when}", "The owner opened a damage claim of {claim_amount}.{description_line}{takeable_line}\n\nAnswer it on the booking page by {answer_due_text}, with your side and any photos. Our team decides after your answer.{claim_hold_line}", _BOOKING),
    "damage_claim_reminder": ("Answer the damage claim: {car_when}", "The owner's damage claim of {claim_amount} is waiting for your answer. Answer it on the booking page by {answer_due_text}. After that, our team may decide without it.", _BOOKING),
    "damage_claim_decided_renter": ("Damage claim decided: {car_when}", "Our team {decision_text} the owner's damage claim of {claim_amount}.{capture_line}{note_line}", _BOOKING),
    "insurance_received": ("Insurance proof received: {car_when}", "Thanks. Our team will check your insurance proof. We will email you when it is accepted or if we need a new document.", _BOOKING),
    "insurance_verified": ("Insurance accepted: {car_when}", "Your insurance proof was accepted.\n\n" + INSURANCE_NOTE, _BOOKING),
    "insurance_rejected": ("Insurance proof not accepted: {car_when}", "Your insurance proof was not accepted.{reason_line}{hold_line}", _BOOKING),
    "review_received": ("New review: {vehicle_name}", "You received a {rating}-star review for this trip.", "/dashboard"),
    # Owner: booking
    "owner_booking_request": ("Request to accept: {car_when}", "You have a new booking request. The renter's card is held. Accept or decline by {deadline}, or the request expires and the hold is released.", _BOOKING),
    "owner_booking_held": ("New booking: {car_when}", "A renter booked your car and the card is held. The booking is confirmed once their documents are approved, by {deadline}.", _BOOKING),
    "owner_booking_expired": ("Request expired: {car_when}", "This booking was not confirmed in time, so the renter's card hold was released and the dates are free again.", _BOOKING),
    "owner_booking_confirmed": ("Confirmed: {car_when}", "A renter paid, so this booking is confirmed. Your payout of {amount} is sent {payout_hours} hours after the trip ends.", _BOOKING),
    "owner_booking_cancelled": ("Canceled: {car_when}", "{cancelled_by_text}.{reason_line} The dates are free again.", _BOOKING),
    "owner_trip_reminder": ("Trip starts soon: {car_when}", "This trip starts soon. Get the car ready for check-in.", _BOOKING),
    "owner_deposit_declined": ("Do not hand over the car yet: {car_when}", "The renter's security deposit hold was declined or could not be renewed. Do not hand over the car until the booking page shows the deposit as held. We asked the renter for another card. If it is still missing at the pickup time, you can cancel without penalty.", _BOOKING),
    "damage_claim_decided_owner": ("Damage claim decided: {car_when}", "Our team {decision_text} your damage claim of {claim_amount}.{owner_capture_line}{note_line}", _BOOKING),
    "damage_claim_answered": ("The renter answered your damage claim: {car_when}", "The renter answered your damage claim of {claim_amount}. You can read the answer on the booking page. Our team decides next; your payout waits until then.", _BOOKING),
    "payout_sent": ("Payout sent: {amount}", "We sent {amount} for this trip to your Stripe account.", "/dashboard/payouts"),
    "claim_money_sent": ("Damage claim money sent: {amount}", "We sent {amount} taken from the renter's deposit for your damage claim to your Stripe account. It comes on top of the trip payout.", "/dashboard/payouts"),
    "owner_transfer_reversed": ("Payout reversed: {car_when}", "The renter's bank ruled against this booking in a card dispute, so {amount} was taken back from your payout. Write to " + SUPPORT + " if you have questions.", _BOOKING),
    "owner_payout_failed": ("Your bank payout failed", "Stripe could not pay out to your bank.{reason_line} Update your bank details in Stripe.", "/dashboard/payouts"),
    # Account and documents
    "welcome": ("Welcome to VRC Rides", "Your email address is confirmed. You can now book cars, list your own, make offers and message owners.", "/vehicles"),
    "verification_submitted": ("We received your {kind_text}", "Thanks. Our team will check your {kind_text} soon. We will email you when it is done.", "/dashboard/identity"),
    "verification_approved": ("Your {kind_text} is approved", "Your {kind_text} was approved.{kind_next}", "/dashboard/identity"),
    "verification_rejected": ("Please send your {kind_text} again", "Your {kind_text} was not approved.{reason_line} Upload new documents and send them again.", "/dashboard/identity"),
    "account_deletion_requested": ("We received your request to delete your account", "We will delete your VRC Rides account and personal data once any open bookings, offers and payouts are settled. If you did not ask for this, write to " + SUPPORT + ".", ""),
    # Messages and saved searches
    "new_message": ("New message from {sender}", "{sender} wrote:\n\n\"{preview}\"", "/dashboard/messages/{conversation_id}"),
    "saved_search_match": ("{count_subject}: {name}", "{count_text} your saved search \"{name}\".", "{path}"),
    # Buying and selling
    "offer_received": ("New offer: {listing_title}, {amount}", "{buyer_name} offered {amount} for your {listing_title}.{message_line} Accept, decline or counter it{expires_line}.", "/dashboard/selling/{listing_id}"),
    "offer_countered": ("Counter-offer: {listing_title}, {amount}", "{counter_text}{message_line} Accept, decline or counter it{expires_line}.", "{path}"),
    "offer_accepted_buyer": ("Offer accepted: {listing_title}", "The seller accepted your offer of {amount}. Next, contact the seller to arrange an inspection, payment and the title transfer: their contact details are on the offer page. VRC Rides does not handle payment, escrow or title transfer.", "/dashboard/buying"),
    "offer_accepted_seller": ("You accepted an offer: {listing_title}", "You accepted {buyer_possessive} offer of {amount}, and the listing now shows as under offer. Next, contact the buyer to arrange an inspection, payment and the title transfer: their contact details are on the offer page. VRC Rides does not handle payment, escrow or title transfer.", "/dashboard/selling/{listing_id}"),
    "offer_declined": ("{declined_subject}: {listing_title}", "{declined_text}", "{path}"),
    "offer_expired": ("{expired_subject}: {listing_title}", "{expired_text}", "{path}"),
    "offer_closed": ("Offer closed: {listing_title}", "Your offer of {amount} is closed. {reason_sentence} This offer is over.", "{similar_path}"),
    "offer_cancelled": ("Deal canceled: {listing_title}", "The seller marked your accepted offer of {amount} as not going ahead, so the deal is canceled.{reason_line}", "{similar_path}"),
    # Account and listing decisions by VRC Rides
    "account_suspended": ("Your VRC Rides account is suspended", "We suspended your account.{reason_line} You can still log in to see your existing trips and their messages. Booking, listing, selling, offers and new chats are paused, and your cars and sale listings are hidden. Upcoming trips are reviewed by our team. If you think this is a mistake, write to " + SUPPORT + ".", "/dashboard"),
    "account_restored": ("Your VRC Rides account is active again", "Your account is active again. Your cars and sale listings are shown again where they were listed before.", "/dashboard"),
    "booking_under_review": ("Booking under review: {car_when}", "Our team is reviewing this booking. It stays booked for now, and we will write to you before the pickup if anything changes. Questions: " + SUPPORT + ".", _BOOKING),
    "listing_hidden": ("Hidden from VRC Rides: {listing_name}", "We hid your {what} {listing_name} from VRC Rides.{reason_line} Existing bookings are not affected. To fix this, reply to this email or write to " + SUPPORT + ".", "/dashboard"),
    "listing_restored": ("Shown again: {listing_name}", "Your {what} {listing_name} is shown on VRC Rides again.", "/dashboard"),
    # Admins
    "admin_alert": ("[Admin] {subject}", "{body}", "{admin_path}"),
    # Older names kept for existing data; nothing sends them.
    "booking_requested": ("Request sent: {car_when}", "Your request was sent to the owner. They have {request_hours} hours to answer. You pay only after they accept.", _BOOKING),
    "kyc_approved": ("You can now list cars", "Your identity was verified. You can now add cars and rent them out. Set up payouts too, so you can get paid.", "/dashboard/my-cars/new"),
    "kyc_denied": ("Update on your identity check", "We could not verify your identity with the document provided. Write to " + SUPPORT + " to send it again.", ""),
}

# Button words where the link alone would not say it well (event -> label).
LABELS = {
    "booking_declined": "See other cars", "booking_hold_expired": "See other cars", "booking_expired": "See other cars",
    "booking_cancelled": "See other cars", "offer_received": "Answer the offer", "offer_countered": "Answer the offer",
    "saved_search_match": "See the matching cars", "admin_alert": "Open in admin", "welcome": "Browse cars",
}


def _with_lines(ctx: dict) -> dict:
    """Optional sentences, blank when their data is missing."""
    out = dict(ctx)
    car = ctx.get('vehicle_name') or ctx.get('listing_title') or 'your car'
    out['car_when'] = f"{car}, {ctx['range']}" if ctx.get('range') else car
    out['reason_line'] = _reason_line(ctx)
    out['reason_sentence'] = sentence(ctx.get('reason'))
    out['description_line'] = f" Their note: {clause(ctx['description'])}." if clause(ctx.get('description')) else ''
    out['note_line'] = f" Note from our team: {sentence(ctx['note'])}" if sentence(ctx.get('note')) else ''
    out['message_line'] = f" Their message: \"{str(ctx['message']).strip()}\"" if str(ctx.get('message') or '').strip() else ''
    out['buyer_name'] = (ctx.get('buyer_name') or '').strip() or 'A buyer'
    out['buyer_possessive'] = f"{ctx['buyer_name'].strip()}'s" if (ctx.get('buyer_name') or '').strip() else "the buyer's"
    out['request_hours'] = settings.BOOKING_REQUEST_EXPIRY_HOURS
    out['payment_minutes'] = settings.BOOKING_PAYMENT_WINDOW_MINUTES
    out['payout_hours'] = settings.PAYOUT_DELAY_HOURS
    out['charge_note_text'] = ctx.get('charge_note') or 'Your booking page says when your card is charged.'
    out['expires_line'] = f" by {ctx['expires_text']}" if ctx.get('expires_text') else ''
    count = ctx.get('count')
    one = str(count) == '1'
    out['count_text'] = f"{count} new car matches" if one else f"{count} new cars match"
    out['count_subject'] = 'A new car for your saved search' if one else 'New cars for your saved search'
    out['keep_text'] = (
        "You already have a VRC Rides account with this email. Log in, then open the link below and choose Add to my "
        "account. This trip then sits with your other trips, messages and receipts in one place, and you no longer "
        "need the private link."
        if ctx.get('has_account') else
        "Add a password to keep this trip and your future trips, with their messages and receipts, in one place. "
        "You will not need to find the private link in your email again. Open the link below and choose Add a password.")
    out['hold_line'] = (" The booking was not approved, so the hold on your card is released and nothing was charged."
                        if ctx.get('hold_released') else " Upload a new document on the booking page.")
    who = ctx.get('cancelled_by')
    out['cancelled_by_text'] = _CANCELED_OWNER.get(who or '', 'This trip was canceled')
    out['declined_by'] = 'Our team' if ctx.get('declined_by') == 'admin' else 'The owner'
    out['who'] = {'renter': 'The renter', 'owner': 'The owner'}.get(ctx.get('by') or '', 'The other party')
    mileage = mileage_text(ctx.get('mileage'), ctx.get('distance_unit') or 'mi') if ctx.get('mileage') not in (None, '') else ''
    out['mileage_line'] = f", with the car at {mileage}" if mileage else ''
    if ctx.get('by') == 'owner':
        out['return_subject'] = 'Trip complete'
        out['return_line'] = ("The owner confirmed the return, so your trip is complete. Any security deposit hold is "
                              "released unless the owner opens a damage claim.")
    else:
        out['return_subject'] = 'Return to confirm'
        out['return_line'] = "The renter recorded the return. Open the booking to check the car and confirm the return."
    decision = ctx.get('decision') or ''
    out['decision_text'] = {'approved': 'approved', 'partly_approved': 'approved in part',
                            'rejected': 'rejected'}.get(decision, 'decided')
    capture = ctx.get('capture_amount')
    taken = decision in ('approved', 'partly_approved') and capture and _positive(capture)
    out['capture_line'] = (f" {capture} is taken from your deposit, which is the whole deposit." if taken
                           and ctx.get('deposit_all_taken') else
                           f" {capture} is taken from your deposit and the rest is released." if taken else
                           ' Nothing is taken from your deposit.' if decision else '')
    out['owner_capture_line'] = (f" {capture} is taken from the renter's deposit and sent to your Stripe account, on "
                                 "top of the trip payout." if taken else
                                 ' Nothing is taken from the deposit.' if decision else '')
    out['reminder_line'] = ({'renter': 'The renter recorded the pickup and is waiting for you to confirm it.',
                             'owner': 'The owner recorded the pickup and is waiting for you to confirm it.'}
                            .get(ctx.get('by') or '', 'The pickup time has passed and the pickup is not recorded yet.'))
    out['return_reminder_line'] = ({'renter': 'The renter recorded the return and is waiting for you to confirm it.',
                                    'owner': 'The owner recorded the return and is waiting for you to confirm it.'}
                                   .get(ctx.get('by') or '', 'The return time has passed and the return is not '
                                        'recorded yet.'))
    out['answer_due_text'] = ctx.get('answer_due_text') or 'the time shown on the booking page'
    held = ctx.get('takeable') not in (None, '') and _positive(ctx.get('takeable'))
    if held:
        out['takeable_line'] = (f" Only up to {ctx['takeable']} can be taken through VRC Rides: the deposit held on "
                                "your card.")
    elif ctx.get('takeable') not in (None, ''):
        out['takeable_line'] = (' No deposit is held for this trip, so nothing can be taken from your card through '
                                'VRC Rides.')
    else:
        out['takeable_line'] = ''
    out['claim_hold_line'] = ' The deposit stays on hold until then.' if held else ''
    out['kind_text'] = _kind(ctx)
    out['kind_next'] = {"driver's license": ' You can book cars that you drive yourself.',
                        'owner verification': ' You can now list cars and get paid.'}.get(ctx.get('kind') or '', '')
    out['cars_line'] = ' These cars are free on the same dates.' if ctx.get('cars') else ''
    out['alternatives_path'] = ctx.get('alternatives_path') or '/vehicles'
    out['alternatives_link'] = _frontend(out['alternatives_path'])
    out['similar_path'] = ctx.get('similar_path') or '/buy'
    out['admin_path'] = ctx.get('admin_path') or '/admin'
    # Offers: who did what, as the person reading reads it.
    seller_side = ctx.get('side') == 'seller' or str(ctx.get('path') or '').startswith('/dashboard/selling')
    amount = ctx.get('amount') or ''
    out['counter_text'] = (f"{out['buyer_name']} answered your counter-offer with {amount}." if seller_side
                           else f"The seller countered your offer with {amount}.")
    if seller_side:
        out['declined_subject'] = 'Counter-offer declined'
        out['declined_text'] = (f"{out['buyer_name']} declined your counter-offer of {amount}. This offer is over; "
                                "the listing stays for sale.")
        out['expired_subject'] = 'Counter-offer expired'
        out['expired_text'] = (f"Your counter-offer of {amount} expired: the buyer did not answer in time. This offer "
                               "is over; the listing stays for sale.")
    else:
        out['declined_subject'] = 'Offer declined'
        out['declined_text'] = f"The seller declined your offer of {amount}. This offer is over."
        out['expired_subject'] = 'Offer expired'
        out['expired_text'] = (f"The seller's counter-offer of {amount} expired: it was not answered in time. This "
                               "offer is over." if ctx.get('made_by') == 'seller' else
                               f"Your offer of {amount} expired: the seller did not answer in time. This offer is over.")
    return out


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


# Buyer emails about a deal that is over point to similar cars instead of the dead offer.
_DEAL_OVER = {'offer_declined', 'offer_expired', 'offer_closed', 'offer_cancelled'}


def link_path(event: str, ctx: dict) -> str:
    if event == 'booking_cancelled':
        return ctx.get('alternatives_path') or '/vehicles'
    if event in _DEAL_OVER and ctx.get('side') != 'seller' and not str(ctx.get('path') or '').startswith('/dashboard/selling'):
        return ctx.get('similar_path') or '/buy'
    if event not in SIMPLE:
        return ''
    return SIMPLE[event][2].format_map(_SafeDict(ctx))


def button_label(event: str, ctx: dict) -> str | None:
    path = link_path(event, ctx)
    if event in _DEAL_OVER and path.startswith('/buy'):
        return 'View similar cars'
    return LABELS.get(event)


# A required value that is missing never leaves a gap: some have a plain fallback, and any other sentence that
# needs a missing value is left out ("*_line", "*_text" and "*_sentence" values are built to be empty-safe).
FALLBACKS = {'deadline': 'the time shown on the booking page', 'payment_minutes': 'a few'}
_FIELD = re.compile(r'\{([a-z_]+)\}')
_SENTENCE = re.compile(r'(?<=[.!?])\s+(?=[A-Z{])')


def _optional(key: str) -> bool:
    return key.endswith(('_line', '_text', '_sentence', '_note'))


def fill(template: str, ctx: dict) -> str:
    values = {k: v for k, v in ctx.items() if v not in (None, '')}
    for key, text in FALLBACKS.items():
        values.setdefault(key, text)
    kept = []
    for paragraph in template.split('\n\n'):
        sentences = [x for x in _SENTENCE.split(paragraph)
                     if all(_optional(k) or k in values for k in _FIELD.findall(x))]
        if sentences:
            kept.append(' '.join(sentences).format_map(_SafeDict(values)))
    return '\n\n'.join(p for p in kept if p.strip())


def render(event: str, ctx: dict) -> tuple[str, str]:
    ctx = _with_lines(prepare(ctx))
    builder = BUILDERS.get(event)
    if builder:
        return builder(ctx)
    if event in SIMPLE:
        subject, body, _path = SIMPLE[event]
        safe = _SafeDict({k: v for k, v in ctx.items()})
        target = link_path(event, ctx)
        link = "" if not target else (target if target.startswith('http') else _frontend(target))
        text = f"{_greeting(ctx)}\n\n{fill(body, ctx)}\n\n" + (f"{link}\n\n" if link else "") + "VRC Rides"
        return subject.format_map(safe), text
    raise ValueError(f"Unknown notification event: {event}")


# ---------------------------------------------------------------------------
# Details box: the car, the times, the amount and (only when allowed) the address.
# ---------------------------------------------------------------------------
# Events whose recipient may be given the exact pickup address. notifications.facts adds the address only when the
# booking is also confirmed or in progress and the recipient is its renter or owner.
# The trip total is shown only where it was or will be charged; a canceled, declined, expired or refunded trip
# shows its own amount (refund, nothing charged) in the text instead.
TOTAL_EVENTS = frozenset({'guest_trip_link', 'guest_keep_trip', 'booking_created', 'booking_held',
                          'booking_owner_approved', 'booking_accepted', 'payment_succeeded', 'trip_reminder'})
ADDRESS_EVENTS = frozenset({'payment_succeeded', 'trip_reminder', 'owner_trip_reminder', 'owner_booking_confirmed',
                            'check_in_done'})
# A trip that will not happen: the box says so, so it never looks like a coming trip.
ENDED_TAGS = {'booking_cancelled': 'Canceled trip', 'owner_booking_cancelled': 'Canceled trip',
              'booking_declined': 'Not approved', 'booking_hold_expired': 'Not confirmed',
              'booking_expired': 'Expired, not booked', 'owner_booking_expired': 'Expired, not booked'}
OFFER_TAGS = {'offer_declined': 'Offer declined', 'offer_expired': 'Offer expired', 'offer_closed': 'Offer closed',
              'offer_cancelled': 'Deal canceled', 'offer_accepted_buyer': 'Offer accepted',
              'offer_accepted_seller': 'Offer accepted'}
# Account emails never carry a car or a trip.
ACCOUNT_ONLY = frozenset({'welcome', 'email_verification', 'password_reset', 'password_changed',
                          'account_suspended', 'account_restored',
                          'account_deletion_requested', 'account_deleted', 'verification_submitted',
                          'verification_approved', 'verification_rejected', 'owner_payout_failed'})


def _strip_zone(text: str, zone: str) -> str:
    return text[: -len(zone) - 2] if zone and text.endswith(f', {zone}') else text


def facts_from_context(ctx: dict, event: str = '') -> dict | None:
    """What the email's details box shows, from the context. None when the email has no car, trip or offer."""
    if event in ACCOUNT_ONLY:
        return None
    if event in ('listing_hidden', 'listing_restored'):
        # Only the car or listing it is about: photo and name, no trip.
        if not ctx.get('card_title'):
            return None
        return {'image': ctx.get('card_image') or '', 'title': ctx['card_title'], 'rows': [], 'tag': '', 'ref': ''}
    if ctx.get('listing_title') and (ctx.get('asking_price') or ctx.get('offer_line')):
        rows = []
        if ctx.get('asking_price'):
            rows.append(('Asking price', ctx['asking_price']))
        if ctx.get('offer_line'):
            rows.append((ctx.get('offer_label') or 'Offer', ctx['offer_line']))
        if ctx.get('listing_place'):
            rows.append(('Place', ctx['listing_place']))
        return {'image': ctx.get('listing_image') or '', 'title': ctx['listing_title'], 'rows': rows,
                'tag': OFFER_TAGS.get(event, ''), 'ref': ''}
    if not (ctx.get('pickup_text') or ctx.get('return_text')):
        return None
    zone = ctx.get('zone_label') or ''
    rows = []
    if ctx.get('renter_name'):
        rows.append(('Renter', ctx['renter_name']))
    if ctx.get('pickup_text'):
        rows.append(('Pickup', _strip_zone(ctx['pickup_text'], zone)))
    if ctx.get('return_text'):
        rows.append(('Return', _strip_zone(ctx['return_text'], zone)))
    if zone and any(r[0] in ('Pickup', 'Return') for r in rows):
        rows.append(('Time zone', zone))
    if ctx.get('facts_total'):
        rows.append(('Total', ctx['facts_total']))
    if ctx.get('deadline_row'):
        rows.append(('Decide by', ctx['deadline_row']))
    if ctx.get('address'):
        rows.append(('Pickup address', ctx['address']))
    if ctx.get('pickup_notes'):
        rows.append(('Pickup notes', ctx['pickup_notes']))
    ref = f"Booking {ctx['booking_id']}" if ctx.get('booking_id') else ''
    return {'image': ctx.get('vehicle_image') or '', 'title': ctx.get('vehicle_name') or '', 'rows': rows,
            'tag': ENDED_TAGS.get(event, ''), 'ref': ref}


def facts_text(facts: dict) -> str:
    lines = [f"[{facts['tag']}]"] if facts.get('tag') else []
    lines += [facts['title']] if facts.get('title') else []
    lines += [f'{label}: {value}' for label, value in facts['rows']]
    if facts.get('ref'):
        lines.append(facts['ref'])
    return '\n'.join(lines)


def cars_text(cars: list[dict]) -> str:
    return '\n'.join(f"{c['name']}, {c['price']}" + (f", {c['place']}" if c.get('place') else '') + f": {c['url']}"
                     for c in cars)


def insert_facts_text(body: str, facts: dict | None, cars: list[dict] | None = None) -> str:
    """Put the details (and any list of cars) in the plain-text part, just before the paragraph with the main link
    (or the sign-off)."""
    blocks = [b for b in ((facts_text(facts) if facts else ''), (cars_text(cars) if cars else '')) if b]
    if not blocks:
        return body
    paragraphs = body.strip().split('\n\n')
    at = len(paragraphs) - 1 if paragraphs and paragraphs[-1].strip().endswith('VRC Rides') else len(paragraphs)
    for i, p in enumerate(paragraphs):
        if p.strip().startswith(('http://', 'https://')):
            at = i
    paragraphs[at:at] = blocks
    return '\n\n'.join(paragraphs)
