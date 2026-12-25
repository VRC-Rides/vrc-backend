"""
Plain-text email content for each transactional event.

Each builder returns (subject, body). Kept as simple functions (not template
files) so there's no template-dir wiring; swap to HTML templates later if you
want richer emails.
"""

from django.conf import settings


def _frontend(path: str) -> str:
    base = getattr(settings, "FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")
    return f"{base}{path}"


def _greeting(ctx: dict) -> str:
    name = ctx.get("first_name") or ""
    return f"Hi {name}," if name else "Hi,"


def booking_created(ctx: dict) -> tuple[str, str]:
    subject = f"Your VRC Rides booking #{ctx['booking_id']} — payment pending"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We've reserved {ctx.get('vehicle_name', 'your vehicle')} for "
        f"{ctx.get('start_date')} to {ctx.get('end_date')}.\n\n"
        f"Total: {ctx.get('currency', 'USD')} {ctx.get('total_amount')}\n\n"
        f"This reservation is held while you complete payment. If payment isn't "
        f"completed soon, the hold is released so others can book.\n\n"
        f"Complete payment: {_frontend('/booking/payment?bookingId=' + str(ctx['booking_id']))}\n\n"
        f"— VRC Rides"
    )
    return subject, body


def payment_succeeded(ctx: dict) -> tuple[str, str]:
    subject = f"Payment received — booking #{ctx['booking_id']} confirmed"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We've received your payment of {ctx.get('currency', 'USD')} "
        f"{ctx.get('amount')} for booking #{ctx['booking_id']}.\n\n"
        f"Your booking is now confirmed. See the details here:\n"
        f"{_frontend('/dashboard/bookings/' + str(ctx['booking_id']))}\n\n"
        f"— VRC Rides"
    )
    return subject, body


def payment_failed(ctx: dict) -> tuple[str, str]:
    subject = f"Payment could not be completed — booking #{ctx['booking_id']}"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We weren't able to process payment for booking #{ctx['booking_id']}.\n\n"
        f"Your reservation is still held for a short while — you can retry payment here:\n"
        f"{_frontend('/booking/payment?bookingId=' + str(ctx['booking_id']))}\n\n"
        f"— VRC Rides"
    )
    return subject, body


def booking_cancelled(ctx: dict) -> tuple[str, str]:
    subject = f"Booking #{ctx['booking_id']} cancelled"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"Booking #{ctx['booking_id']} has been cancelled"
        f"{' because payment was not completed in time' if ctx.get('reason') == 'expired' else ''}.\n\n"
        f"You can browse and book again any time: {_frontend('/vehicles')}\n\n"
        f"— VRC Rides"
    )
    return subject, body


def refund_issued(ctx: dict) -> tuple[str, str]:
    subject = f"Refund issued for booking #{ctx['booking_id']}"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"A refund of {ctx.get('currency', 'USD')} {ctx.get('amount')} has been issued for "
        f"booking #{ctx['booking_id']}. It may take a few business days to appear on your "
        f"statement.\n\n"
        f"— VRC Rides"
    )
    return subject, body


def kyc_approved(ctx: dict) -> tuple[str, str]:
    subject = "You're verified — you can now list vehicles"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"Your identity has been verified. You can now add vehicles and start hosting:\n"
        f"{_frontend('/dashboard/my-cars/new')}\n\n"
        f"Don't forget to set up payouts so you can get paid:\n"
        f"{_frontend('/dashboard/payouts')}\n\n"
        f"— VRC Rides"
    )
    return subject, body


def kyc_denied(ctx: dict) -> tuple[str, str]:
    subject = "Update on your identity verification"
    body = (
        f"{_greeting(ctx)}\n\n"
        f"We weren't able to verify your identity with the document provided. "
        f"Please contact support to resubmit.\n\n"
        f"— VRC Rides"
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
    "booking_requested": ("Request sent for {vehicle_name}", "Your request for {start_date} to {end_date} was sent to the owner. They have 24 hours to respond. You pay only after they accept.", "/dashboard/bookings/{booking_id}"),
    "owner_booking_request": ("New booking request: {vehicle_name}", "You have a request for {start_date} to {end_date}. Accept or decline within 24 hours.", "/dashboard/bookings/{booking_id}"),
    "booking_accepted": ("Request accepted: pay within 60 minutes", "The owner accepted your request for {vehicle_name}. Complete payment within 60 minutes to confirm.", "/booking/payment?bookingId={booking_id}"),
    "booking_declined": ("Request declined", "The owner declined your request for {vehicle_name}. You were not charged.", "/vehicles"),
    "booking_expired": ("Booking expired", "Your booking for {vehicle_name} expired before it was confirmed. You were not charged.", "/vehicles"),
    "owner_booking_confirmed": ("Booking #{booking_id} confirmed", "A renter paid for booking #{booking_id}. Your payout of {currency} {amount} is sent 24 hours after the trip is completed.", "/dashboard/bookings/{booking_id}"),
    "owner_booking_cancelled": ("Booking #{booking_id} cancelled", "Booking #{booking_id} for {vehicle_name} was cancelled by the {cancelled_by}.", "/dashboard/bookings/{booking_id}"),
    "payout_sent": ("Payout sent: {currency} {amount}", "We sent {currency} {amount} for booking #{booking_id} to your Stripe account.", "/dashboard/payouts"),
    "owner_payout_failed": ("Your bank payout failed", "Stripe could not pay out to your bank: {reason}. Update your details in Stripe.", "/dashboard/payouts"),
    "deposit_declined": ("Your deposit hold was declined", "We could not place the {currency} {amount} security deposit hold for booking #{booking_id}. Please contact the owner or support before pickup.", "/dashboard/bookings/{booking_id}"),
    "owner_transfer_reversed": ("Payout reversed after a lost dispute", "The renter's bank ruled against booking #{booking_id} in a card dispute, so {currency} {amount} was taken back from your payout. Contact support if you have questions.", "/dashboard/bookings/{booking_id}"),
    "owner_deposit_declined": ("Renter's deposit hold was declined", "The security deposit hold for booking #{booking_id} was declined or could not be renewed. Our team has been alerted and will contact you; before pickup you may cancel with a full refund to the renter.", "/dashboard/bookings/{booking_id}"),
    "admin_alert": ("[Admin] {subject}", "{body}", "/admin"),
    "verification_submitted": ("We received your documents", "Thanks. An admin will review your {kind} documents soon.", "/dashboard/identity"),
    "verification_approved": ("You're approved", "Your {kind} verification was approved.", "/dashboard/identity"),
    "verification_rejected": ("Please resubmit your documents", "Your {kind} verification was not approved: {reason}. You can upload new documents and resubmit.", "/dashboard/identity"),
    "new_message": ("New message from {sender}", "{preview}", "/dashboard/messages/{conversation_id}"),
    "offer_received": ("New offer on {listing_title}", "You received an offer of {currency} {amount}.", "/dashboard/selling/{listing_id}"),
    "offer_countered": ("Counter-offer on {listing_title}", "You received a counter-offer of {currency} {amount}.", "/dashboard/buying"),
    "offer_accepted_buyer": ("Offer accepted: {listing_title}", "Your offer of {currency} {amount} was accepted. You can now see the seller's contact details. VRC Rides does not handle payment, escrow or title transfer: you and the seller complete the sale directly.", "/dashboard/buying"),
    "offer_accepted_seller": ("You accepted an offer: {listing_title}", "You accepted {currency} {amount}. The listing is now under offer and you can see the buyer's contact details. VRC Rides does not handle payment, escrow or title transfer: you and the buyer complete the sale directly.", "/dashboard/selling/{listing_id}"),
    "offer_closed": ("Offer closed: {listing_title}", "Your offer was closed: {reason}", "/dashboard/buying"),
    "offer_cancelled": ("Deal cancelled: {listing_title}", "The seller marked the accepted deal as not going ahead.", "/dashboard/buying"),
    "offer_expired": ("Offer expired: {listing_title}", "An offer expired without a response.", "/dashboard"),
    "offer_declined": ("Offer declined: {listing_title}", "Your offer was declined.", "/dashboard/buying"),
    "saved_search_match": ("New cars match your saved search", "{count} new car(s) match \"{name}\".", "{path}"),
    "damage_claim_opened": ("Damage claim opened for booking #{booking_id}", "The owner opened a damage claim. Payout and deposit release are paused while an admin reviews it.", "/dashboard/bookings/{booking_id}"),
    "trip_reminder": ("Your trip starts soon: {vehicle_name}", "Your trip with {vehicle_name} starts {start_date}. Check pickup details and your licence before you go.", "/dashboard/bookings/{booking_id}"),
    "owner_trip_reminder": ("Trip tomorrow: {vehicle_name}", "Booking #{booking_id} for {vehicle_name} starts {start_date}. Get the car ready for check-in.", "/dashboard/bookings/{booking_id}"),
    "review_received": ("You received a review", "You received a {rating}-star review for booking #{booking_id}.", "/dashboard"),
    "insurance_rejected": ("Insurance proof not accepted", "Your insurance proof for booking #{booking_id} was not accepted: {reason}. Upload a new document within {window_minutes} minutes to keep the booking.", "/dashboard/bookings/{booking_id}"),
    "insurance_verified": ("Insurance accepted: you can pay now", "Your insurance proof for booking #{booking_id} was accepted. Pay within {window_minutes} minutes to confirm the booking.", "/dashboard/bookings/{booking_id}"),
}


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def render(event: str, ctx: dict) -> tuple[str, str]:
    builder = BUILDERS.get(event)
    if builder:
        return builder(ctx)
    if event in SIMPLE:
        subject, body, path = SIMPLE[event]
        safe = _SafeDict({k: v for k, v in ctx.items()})
        text = (
            f"{_greeting(ctx)}\n\n{body.format_map(safe)}\n\n"
            f"{_frontend(path.format_map(safe)) if not path.format_map(safe).startswith('http') else path.format_map(safe)}\n\n— VRC Rides"
        )
        return subject.format_map(safe), text
    raise ValueError(f"Unknown notification event: {event}")
