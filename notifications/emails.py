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
        f"{_frontend('/customer/bookings/' + str(ctx['booking_id']))}\n\n"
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
        f"{_frontend('/host/vehicles/new')}\n\n"
        f"Don't forget to set up payouts so you can get paid:\n"
        f"{_frontend('/host/payouts')}\n\n"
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


def render(event: str, ctx: dict) -> tuple[str, str]:
    builder = BUILDERS.get(event)
    if not builder:
        raise ValueError(f"Unknown notification event: {event}")
    return builder(ctx)
