"""
Buy and sell rules. All offer state changes lock the listing row first, so two
acceptances (or an accept racing a counter/withdraw) cannot both win; the
partial unique constraint `one_accepted_offer_per_listing` is the backstop.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from bookings.models import Booking
from vrcrides.access import is_admin, is_org_member

from .models import Offer, SaleListing

L = SaleListing.Status
O = Offer.Status


class MarketplaceError(Exception):
    pass


def _notify(user, event, **context):
    from notifications.services import notify

    notify(user=user, event=event, context=context)


def is_seller(user, listing: SaleListing) -> bool:
    return bool(user and user.is_authenticated and is_org_member(user, listing.organization_id))


def seller_user(listing: SaleListing):
    return listing.organization.owner


def publish_issues(listing: SaleListing) -> list[str]:
    """Same owner-approval gate as rentals (no payouts needed: no money moves through VRC Rides)."""
    issues = []
    if not listing.organization.is_verified:
        issues.append('Get your identity and ownership documents approved')
    if not (listing.asking_price and listing.asking_price > 0):
        issues.append('Set an asking price')
    if not listing.images.exists():
        issues.append('Add at least one photo')
    if listing.vehicle_id and listing.vehicle.organization_id != listing.organization_id:
        issues.append('The linked car must be one of your own')
    return issues


def publish(listing: SaleListing, user) -> SaleListing:
    if not (is_seller(user, listing) or is_admin(user)):
        raise MarketplaceError('Only the seller can publish this listing.')
    if listing.status not in (L.DRAFT, L.WITHDRAWN):
        raise MarketplaceError('Only a draft or withdrawn listing can be published.')
    issues = publish_issues(listing)
    if issues:
        raise MarketplaceError('Before publishing: ' + '; '.join(issues) + '.')
    listing.status = L.ACTIVE
    listing.published_at = listing.published_at or timezone.now()
    try:
        with transaction.atomic():
            listing.save(update_fields=['status', 'published_at', 'updated_at'])
    except IntegrityError as exc:
        raise MarketplaceError('This car already has an open sale listing.') from exc
    return listing


def withdraw(listing: SaleListing, user) -> SaleListing:
    if not (is_seller(user, listing) or is_admin(user)):
        raise MarketplaceError('Only the seller can withdraw this listing.')
    with transaction.atomic():
        listing = SaleListing.objects.select_for_update().get(pk=listing.pk)
        if listing.status in (L.SOLD, L.WITHDRAWN):
            raise MarketplaceError('This listing is already closed.')
        listing.status = L.WITHDRAWN
        listing.save(update_fields=['status', 'updated_at'])
        _close_open_offers(listing, O.DECLINED, reason='The seller withdrew the listing.')
        for offer in listing.offers.filter(status=O.ACCEPTED):
            offer.status = O.CANCELLED
            offer.save(update_fields=['status'])
            _notify(offer.buyer, 'offer_cancelled', listing_title=listing.title, listing_id=listing.id,
                    offer_id=offer.id, amount=str(offer.amount), currency=offer.currency)
    return listing


def _close_open_offers(listing, status, *, reason, exclude_id=None):
    qs = listing.offers.filter(status=O.PENDING)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    for offer in qs.select_related('buyer'):
        offer.status = status
        offer.responded_at = timezone.now()
        offer.save(update_fields=['status', 'responded_at'])
        _notify(offer.buyer, 'offer_closed', listing_title=listing.title, listing_id=listing.id, reason=reason,
                offer_id=offer.id, amount=str(offer.amount), currency=offer.currency)


def make_offer(listing: SaleListing, buyer, amount, message: str = '') -> Offer:
    amount = Decimal(str(amount))
    if amount <= 0:
        raise MarketplaceError('Enter an offer amount.')
    with transaction.atomic():
        listing = SaleListing.objects.select_for_update(of=('self',)).select_related('organization').get(pk=listing.pk)
        if is_seller(buyer, listing):
            raise MarketplaceError('You cannot make an offer on your own listing.')
        if listing.status != L.ACTIVE or listing.hidden_at or getattr(listing.organization.owner, 'suspended_at', None):
            raise MarketplaceError('This listing is not accepting offers.')
        if not listing.negotiable and amount != listing.asking_price:
            raise MarketplaceError('The price is fixed for this listing: offer the asking price.')
        if listing.offers.filter(buyer=buyer, status=O.PENDING).exists():
            raise MarketplaceError('You already have an open offer on this listing. Withdraw it to make a new one.')
        offer = Offer.objects.create(
            listing=listing, buyer=buyer, made_by=Offer.Party.BUYER, amount=amount, currency=listing.currency,
            message=(message or '')[:2000],
            expires_at=timezone.now() + timedelta(hours=settings.OFFER_EXPIRY_HOURS),
        )
    _notify(seller_user(listing), 'offer_received', listing_title=listing.title, listing_id=listing.id,
            amount=str(amount), currency=listing.currency, buyer_name=buyer.first_name or 'A buyer',
            message=(message or '')[:300], offer_id=offer.id)
    return offer


def _party(user, offer: Offer) -> str | None:
    if offer.buyer_id == getattr(user, 'id', None):
        return Offer.Party.BUYER
    if is_seller(user, offer.listing):
        return Offer.Party.SELLER
    return None


def _lock(offer: Offer):
    listing = SaleListing.objects.select_for_update(of=('self',)).select_related('organization').get(
        pk=offer.listing_id)
    offer = Offer.objects.select_for_update(of=('self',)).select_related('buyer').get(pk=offer.pk)
    offer.listing = listing
    if offer.status == O.PENDING and offer.expires_at <= timezone.now():
        offer.status = O.EXPIRED
        offer.save(update_fields=['status'])
        raise MarketplaceError('This offer has expired.')
    return listing, offer


def _responder_check(user, offer):
    party = _party(user, offer)
    if party is None:
        raise MarketplaceError('This offer is not yours to answer.')
    if party == offer.made_by:
        raise MarketplaceError('Wait for the other party to respond to your offer.')
    if offer.status != O.PENDING:
        raise MarketplaceError(f'This offer is {offer.get_status_display().lower()}.')
    return party


def accept_offer(offer: Offer, user) -> Offer:
    with transaction.atomic():
        listing, offer = _lock(offer)
        _responder_check(user, offer)
        if listing.status != L.ACTIVE:
            raise MarketplaceError('This listing is no longer accepting offers.')
        offer.status = O.ACCEPTED
        offer.responded_at = timezone.now()
        try:
            with transaction.atomic():
                offer.save(update_fields=['status', 'responded_at'])
        except IntegrityError as exc:
            raise MarketplaceError('Another offer was already accepted.') from exc
        listing.status = L.UNDER_OFFER
        listing.save(update_fields=['status', 'updated_at'])
        _close_open_offers(listing, O.DECLINED, reason='The seller accepted another offer.', exclude_id=offer.id)
    ctx = dict(listing_title=listing.title, listing_id=listing.id, amount=str(offer.amount), currency=offer.currency,
               offer_id=offer.id)
    _notify(offer.buyer, 'offer_accepted_buyer', **ctx)
    _notify(seller_user(listing), 'offer_accepted_seller', **ctx)
    return offer


def decline_offer(offer: Offer, user) -> Offer:
    with transaction.atomic():
        listing, offer = _lock(offer)
        _responder_check(user, offer)
        offer.status = O.DECLINED
        offer.responded_at = timezone.now()
        offer.save(update_fields=['status', 'responded_at'])
    # offer.made_by wrote the offer being declined; the one who answered is the other side.
    if offer.made_by == Offer.Party.BUYER:
        _notify(offer.buyer, 'offer_declined', listing_title=listing.title, listing_id=listing.id,
                path='/dashboard/buying', offer_id=offer.id, amount=str(offer.amount), currency=offer.currency,
                side='buyer')
    else:
        _notify(seller_user(listing), 'offer_declined', listing_title=listing.title, listing_id=listing.id,
                path=f'/dashboard/selling/{listing.id}', offer_id=offer.id, amount=str(offer.amount),
                currency=offer.currency, side='seller', buyer_name=offer.buyer.first_name or '')
    return offer


def counter_offer(offer: Offer, user, amount, message: str = '') -> Offer:
    amount = Decimal(str(amount))
    if amount <= 0:
        raise MarketplaceError('Enter a counter amount.')
    with transaction.atomic():
        listing, offer = _lock(offer)
        party = _responder_check(user, offer)
        if listing.status != L.ACTIVE:
            raise MarketplaceError('This listing is no longer accepting offers.')
        if not listing.negotiable:
            raise MarketplaceError('The price is fixed for this listing.')
        offer.status = O.COUNTERED
        offer.responded_at = timezone.now()
        offer.save(update_fields=['status', 'responded_at'])
        counter = Offer.objects.create(
            listing=listing, buyer=offer.buyer, made_by=party, parent=offer, amount=amount,
            currency=listing.currency, message=(message or '')[:2000],
            expires_at=timezone.now() + timedelta(hours=settings.OFFER_EXPIRY_HOURS),
        )
    if party == Offer.Party.SELLER:
        other, path, who = offer.buyer, '/dashboard/buying', 'The seller'
    else:
        other, path, who = seller_user(listing), f'/dashboard/selling/{listing.id}', offer.buyer.first_name or 'The buyer'
    _notify(other, 'offer_countered', listing_title=listing.title, listing_id=listing.id, amount=str(amount),
            currency=listing.currency, path=path, from_party=who, message=(message or '')[:300], offer_id=counter.id,
            side='buyer' if party == Offer.Party.SELLER else 'seller', buyer_name=offer.buyer.first_name or '')
    return counter


def withdraw_offer(offer: Offer, user) -> Offer:
    with transaction.atomic():
        listing, offer = _lock(offer)
        if _party(user, offer) != offer.made_by:
            raise MarketplaceError('Only the party who made this offer can withdraw it.')
        if offer.status != O.PENDING:
            raise MarketplaceError(f'This offer is {offer.get_status_display().lower()}.')
        offer.status = O.WITHDRAWN
        offer.responded_at = timezone.now()
        offer.save(update_fields=['status', 'responded_at'])
    return offer


def reopen(listing: SaleListing, user, reason: str = '') -> SaleListing:
    """The deal fell through: back to active; the accepted offer is cancelled and the buyer is told why."""
    if not (is_seller(user, listing) or is_admin(user)):
        raise MarketplaceError('Only the seller can reopen this listing.')
    reason = (reason or '').strip()[:2000]
    if not reason:
        raise MarketplaceError('Tell the buyer why the deal is not going ahead.')
    with transaction.atomic():
        listing = SaleListing.objects.select_for_update().get(pk=listing.pk)
        if listing.status != L.UNDER_OFFER:
            raise MarketplaceError('Only a listing under offer can be reopened.')
        accepted = list(listing.offers.filter(status=O.ACCEPTED).select_related('buyer'))
        for offer in accepted:
            offer.status = O.CANCELLED
            offer.closed_reason = reason
            offer.save(update_fields=['status', 'closed_reason'])
        listing.status = L.ACTIVE
        listing.save(update_fields=['status', 'updated_at'])
    for offer in accepted:
        _notify(offer.buyer, 'offer_cancelled', listing_title=listing.title, listing_id=listing.id,
                offer_id=offer.id, amount=str(offer.amount), currency=offer.currency, reason=reason)
    return listing


def future_rental_blockers(listing: SaleListing) -> int:
    if not listing.vehicle_id:
        return 0
    return Booking.objects.filter(
        vehicle_id=listing.vehicle_id, status__in=Booking.HOLDING_STATUSES, end_at__gt=timezone.now()
    ).count()


def mark_sold(listing: SaleListing, user) -> SaleListing:
    if not (is_seller(user, listing) or is_admin(user)):
        raise MarketplaceError('Only the seller can mark this listing sold.')
    with transaction.atomic():
        listing = SaleListing.objects.select_for_update(of=('self',)).select_related('vehicle').get(pk=listing.pk)
        if listing.status not in (L.ACTIVE, L.UNDER_OFFER):
            raise MarketplaceError('Only an active or under-offer listing can be marked sold.')
        if listing.vehicle_id:
            # Lock the car too, so a booking cannot slip in while we check.
            from assets.models import Vehicle

            Vehicle.objects.select_for_update().get(pk=listing.vehicle_id)
            count = future_rental_blockers(listing)
            if count:
                raise MarketplaceError(
                    f'This car has {count} upcoming rental booking(s). Complete or cancel them before marking it sold.'
                )
        listing.status = L.SOLD
        listing.sold_at = timezone.now()
        listing.save(update_fields=['status', 'sold_at', 'updated_at'])
        _close_open_offers(listing, O.DECLINED, reason='The car was sold.')
        if listing.vehicle_id:
            listing.vehicle.is_active = False
            listing.vehicle.save(update_fields=['is_active'])
    return listing


def contacts_for(offer: Offer, viewer) -> dict | None:
    """Once an offer is accepted, buyer and seller see each other's contact details."""
    if offer.status != O.ACCEPTED:
        return None
    party = _party(viewer, offer)
    if party is None and not is_admin(viewer):
        return None
    seller = seller_user(offer.listing)

    def card(u):
        return {'name': f'{u.first_name} {u.last_name}'.strip() or u.email.split('@')[0], 'email': u.email,
                'phone': getattr(u, 'phone_number', '') or ''}

    return {'buyer': card(offer.buyer), 'seller': card(seller)}


def buyer_has_accepted_offer(listing: SaleListing, user) -> bool:
    return listing.offers.filter(buyer=user, status=O.ACCEPTED).exists()


def expire_offers(now=None) -> int:
    now = now or timezone.now()
    expired = 0
    for offer in Offer.objects.filter(status=O.PENDING, expires_at__lte=now).select_related('listing', 'buyer'):
        updated = Offer.objects.filter(pk=offer.pk, status=O.PENDING).update(status=O.EXPIRED)
        if updated:
            expired += 1
            target = offer.buyer if offer.made_by == Offer.Party.BUYER else seller_user(offer.listing)
            path = '/dashboard/buying' if target == offer.buyer else f'/dashboard/selling/{offer.listing_id}'
            _notify(target, 'offer_expired', listing_title=offer.listing.title, listing_id=offer.listing_id, path=path,
                    offer_id=offer.id, amount=str(offer.amount), currency=offer.currency, made_by=offer.made_by,
                    side='buyer' if target == offer.buyer else 'seller')
    return expired
