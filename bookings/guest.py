"""
Guest checkout: book without an account, manage the trip through a private link.

* Each guest booking gets its own hidden account (`User.is_guest`): placeholder login email, no password, so it can
  never log in and never touches an existing account with the same email. Its emails go to `guest_email`.
* The trip link is `/trip/<token>`: 256 random bits, only a SHA-256 is stored, it expires
  GUEST_LINK_DAYS_AFTER_TRIP days after the return date, can be replaced (all older links revoked), and opens only
  its own booking (bookings/guest_auth.py limits it to that trip's endpoints).
* `proven` links went to the guest's email (QA: shown on screen, because QA sends no email). Only a proven link may
  add a password or move the trip into an account; the link the booking page gets back right away is not proven,
  because anyone can type any email.
* If the email already has an account, nothing about it is shown or changed: the person logs in and claims the trip
  with a proven link.
"""

import hashlib
import secrets
import uuid
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .models import Booking, GuestTripLink

GUEST_EMAIL_DOMAIN = 'guest.vrcrides.invalid'  # .invalid can never receive mail (RFC 2606)


def qa_tools_on() -> bool:
    """QA-only helpers (sample documents, test payments, on-screen trip link). Refused at start-up outside
    staging/development (vrcrides/environment.py) and checked again here."""
    return bool(getattr(settings, 'QA_TOOLS', False)) and settings.ENVIRONMENT in ('staging', 'development')


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _link_expiry(booking: Booking, *, proven: bool):
    until_trip = booking.end_at + timedelta(days=settings.GUEST_LINK_DAYS_AFTER_TRIP)
    if proven:
        return until_trip
    # The link the booking page holds right after checkout: enough to pay and upload, not a long-lived key.
    return min(until_trip, timezone.now() + timedelta(days=2))


def issue_link(booking: Booking, *, proven: bool) -> str:
    """A new private link for the trip. Returns the raw token (shown once, never stored)."""
    token = secrets.token_urlsafe(32)
    GuestTripLink.objects.create(booking=booking, token_hash=hash_token(token), proven=proven,
                                 expires_at=_link_expiry(booking, proven=proven))
    return token


def find_link(token: str) -> GuestTripLink | None:
    """The active link for a token, or None (unknown, expired, revoked, or the trip left the guest account)."""
    if not token or len(token) > 200:
        return None
    link = GuestTripLink.objects.select_related('booking', 'booking__user').filter(token_hash=hash_token(token)).first()
    if link is None or link.revoked_at is not None or link.expires_at <= timezone.now():
        return None
    if not link.booking.user.is_guest:  # claimed into an account: the account logs in instead
        return None
    return link


def replace_links(booking: Booking, *, proven: bool) -> str:
    """Revoke every link of the trip and issue a new one."""
    with transaction.atomic():
        GuestTripLink.objects.filter(booking=booking, revoked_at__isnull=True).update(revoked_at=timezone.now())
        return issue_link(booking, proven=proven)


def create_guest_user(*, email: str, first_name: str, last_name: str, phone: str):
    User = get_user_model()
    user = User(email=f'guest-{uuid.uuid4().hex}@{GUEST_EMAIL_DOMAIN}', first_name=first_name[:120],
                last_name=last_name[:120], phone_number=phone[:20], is_guest=True, guest_email=email.lower())
    user.set_unusable_password()
    user.save()
    return user


# ---------------------------------------------------------------------------
# QA sample documents ("Use sample documents"): approved automatically, QA only
# ---------------------------------------------------------------------------
def sample_license(user):
    from users.models import DriverLicense, ReviewStatus

    today = timezone.localdate()
    values = {'legal_name': user.display_name if hasattr(user, 'display_name') else 'Sample Driver',
              'license_number': 'SAMPLE1234', 'issuing_country': 'US', 'issuing_region': 'ID',
              'expiry_date': date(today.year + 5, 12, 31), 'date_of_birth': date(today.year - 35, 1, 1),
              'status': ReviewStatus.APPROVED, 'rejection_reason': '', 'reviewed_at': timezone.now()}
    licence, _ = DriverLicense.objects.update_or_create(user=user, defaults=values)
    return licence


def sample_insurance(booking: Booking, user):
    from insurance.models import BookingInsurance

    record, _ = BookingInsurance.objects.update_or_create(
        booking=booking,
        defaults={'source': BookingInsurance.Source.RENTER_PROOF, 'status': BookingInsurance.Status.VERIFIED,
                  'provider_name': 'Sample Insurance (QA)', 'policy_number': 'SAMPLE-QA', 'submitted_by': user},
    )
    return record


# ---------------------------------------------------------------------------
# Keep the trip: add a password, or move it into an existing account
# ---------------------------------------------------------------------------
def account_for_email(email: str):
    User = get_user_model()
    return User.objects.filter(email__iexact=email, is_guest=False, is_active=True).first()


def convert_to_account(guest, *, password: str):
    """A proven guest whose email has no account becomes that account (the trip stays with it)."""
    with transaction.atomic():
        guest = type(guest).objects.select_for_update().get(pk=guest.pk)
        if not guest.is_guest:
            return guest
        if account_for_email(guest.guest_email):  # someone signed up with it meanwhile: leave it alone
            return None
        guest.email = guest.guest_email
        guest.is_guest = False
        guest.guest_email = ''
        guest.set_password(password)
        guest.email_verified_at = guest.email_verified_at or timezone.now()  # the emailed link proved it
        guest.save()
        GuestTripLink.objects.filter(booking__user=guest, revoked_at__isnull=True).update(revoked_at=timezone.now())
    return guest


def claim_trip(link: GuestTripLink, account) -> Booking:
    """Move a guest trip into the logged-in account whose email matches. Everything tied to the hidden guest
    account (payments, license, insurance, messages, photos) moves with it."""
    from django.apps import apps

    guest = link.booking.user
    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=link.booking_id)
        for model in apps.get_models():
            for field in model._meta.get_fields():
                if field.related_model is not type(guest) or model is type(guest) or not field.concrete:
                    continue
                if getattr(field, 'many_to_one', False):
                    _move(model, field, guest, account)
                elif getattr(field, 'many_to_many', False):  # e.g. conversation participants
                    for obj in model._default_manager.filter(**{field.name: guest}):
                        getattr(obj, field.name).remove(guest)
                        getattr(obj, field.name).add(account)
        GuestTripLink.objects.filter(booking=booking, revoked_at__isnull=True).update(revoked_at=timezone.now())
        booking.refresh_from_db()
    _move_license(guest, account)
    guest.is_active = False
    guest.save(update_fields=['is_active'])
    return booking


def _move(model, field, guest, account):
    if model._meta.label in ('token_blacklist.OutstandingToken', 'token_blacklist.BlacklistedToken'):
        return
    model._default_manager.filter(**{field.name: guest}).update(**{field.name: account})


def _move_license(guest, account):
    """The license is one per person: keep the account's own if it has one, else take the guest's."""
    from users.models import DriverLicense

    if not DriverLicense.objects.filter(user=account).exists():
        DriverLicense.objects.filter(user=guest).update(user=account)
