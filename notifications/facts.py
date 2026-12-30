"""Facts for an email, read from the database when the email is sent (never stored with the notification).

Reading at sending time means the address follows the booking's state at that moment: an email that waits in a queue
cannot carry the pickup address of a booking that has since been canceled. The same goes for offers (the amount and
who made it) and saved searches (the cars that match now)."""

from urllib.parse import urlencode

from django.conf import settings
from django.core import signing

from .emails import ADDRESS_EVENTS, ENDED_TAGS, TOTAL_EVENTS, money_text

UNSUBSCRIBE_SALT = 'vrc.saved-search-stop'
MAX_CARS = 3


def _absolute(url: str) -> str:
    if not url or url.startswith(('http://', 'https://')):
        return url or ''
    base = (getattr(settings, 'PUBLIC_API_URL', '') or getattr(settings, 'FRONTEND_BASE_URL', '')).rstrip('/')
    return f"{base}/{url.lstrip('/')}"


def _site(path: str) -> str:
    return f"{settings.FRONTEND_BASE_URL.rstrip('/')}{path}"


def image_url(image_field, size: str = 'large') -> str:
    """Absolute URL of the email copy (JPEG, fixed 3:2 shape) of a stored photo; '' when there is none."""
    from vrcrides.imaging import email_jpeg

    if not image_field:
        return ''
    try:
        name = email_jpeg(image_field, size)
    except Exception:  # noqa: BLE001 - a photo problem never stops an email; the box is shown without it
        return ''
    return _absolute(image_field.storage.url(name)) if name else ''


def vehicle_image_url(vehicle, size: str = 'large') -> str:
    image = vehicle.images.order_by('position', 'id').first()
    return image_url(image.image, size) if image is not None and image.image else ''


def listing_image_url(listing, size: str = 'large') -> str:
    image = listing.images.order_by('id').first() if hasattr(listing, 'images') else None
    if image is not None and image.image:
        return image_url(image.image, size)
    return vehicle_image_url(listing.vehicle, size) if listing.vehicle_id else ''


def address_text(vehicle) -> str:
    parts = [vehicle.address_line, vehicle.city, ' '.join(x for x in (vehicle.state, vehicle.postal_code) if x)]
    return ', '.join(p for p in parts if p)


def place_text(obj) -> str:
    """"Hillcrest, San Diego" or "Boise, ID": the public area, never the street address."""
    first = getattr(obj, 'neighborhood', '') or ''
    city = getattr(obj, 'city', '') or ''
    if first and city:
        return f'{first}, {city}'
    return ', '.join(x for x in (city, getattr(obj, 'state', '') or '') if x)


def _car_row(car, *, total=None, query: dict | None = None) -> dict:
    price = money_text(car.currency, total) + ' total' if total is not None else \
        money_text(car.currency, car.daily_rate) + ' a day'
    return {'name': car.name, 'price': price, 'place': place_text(car), 'image': vehicle_image_url(car, 'thumb'),
            'url': _site(f'/vehicles/{car.id}' + (f'?{urlencode(query)}' if query else ''))}


def alternatives(booking) -> tuple[list[dict], str]:
    """Up to three other cars free for this booking's exact times, nearest first, and the search link for them."""
    from bookings.availability import free_alternatives
    from bookings.services import local_day

    vehicle = booking.vehicle
    dates = {'start_date': local_day(vehicle, booking.start_at), 'end_date': local_day(vehicle, booking.end_at)}
    try:
        cars = free_alternatives(vehicle, booking.start_at, booking.end_at, limit=MAX_CARS)[:MAX_CARS]
    except Exception:  # noqa: BLE001 - suggestions are a courtesy; the email goes out without them
        cars = []
    where = ', '.join(x for x in (vehicle.city, vehicle.state) if x)
    path = '/vehicles?' + urlencode({**dates, **({'where': where} if where else {})})
    return [_car_row(c, total=getattr(c, 'quote_total', None), query=dates) for c in cars], path


def unsubscribe_url(saved_id: int) -> str:
    token = signing.dumps({'s': saved_id}, salt=UNSUBSCRIBE_SALT)
    base = (getattr(settings, 'PUBLIC_API_URL', '') or 'http://localhost:8000').rstrip('/')
    return f'{base}/api/saved-searches/stop/?{urlencode({"t": token})}'


def read_unsubscribe(token: str) -> int | None:
    try:
        return int(signing.loads(token, salt=UNSUBSCRIBE_SALT)['s'])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None


def saved_search_path(saved) -> str:
    """The results page for exactly this saved search (the page calls the place `where`)."""
    params = {k: str(v) for k, v in (saved.params or {}).items() if v not in (None, '')}
    if 'near' in params:
        params['where'] = params.pop('near')
    base = '/vehicles' if saved.kind == 'rent' else '/buy'
    return f'{base}?{urlencode(params)}' if params else base


def saved_search_cars(saved, since=None) -> list[dict]:
    """The newest cars that match the saved search (up to three), with photo, price and place."""
    from rest_framework.exceptions import ValidationError

    params = {k: str(v) for k, v in (saved.params or {}).items()}
    try:
        if saved.kind == 'rent':
            from assets.listing import publicly_listed
            from assets.models import Vehicle
            from assets.search import apply_distance, search_vehicles

            rows = apply_distance(search_vehicles(publicly_listed(Vehicle.objects.all()), params), params)
            if since:
                rows = rows.filter(created_at__gt=since)
            query = {k: params[k] for k in ('start_date', 'end_date') if params.get(k)}
            return [_car_row(c, query=query or None) for c in rows.order_by('-created_at')[:MAX_CARS]]
        from marketplace.models import SaleListing
        from marketplace.search import public_listings, search_listings

        rows = search_listings(public_listings(SaleListing.objects.all()), params).filter(
            status=SaleListing.Status.ACTIVE)
        if since:
            rows = rows.filter(published_at__gt=since)
        return [{'name': x.title, 'price': money_text(x.currency, x.asking_price), 'place': place_text(x),
                 'image': listing_image_url(x, 'thumb'), 'url': _site(f'/buy/{x.id}')}
                for x in rows.order_by('-published_at')[:MAX_CARS]]
    except (ValidationError, ValueError):
        return []


def _expires_text(offer) -> str:
    """The offer deadline in the car's own time, zone named (the listing's place, vrcrides/place_zones.py)."""
    from types import SimpleNamespace

    from bookings.services import local_time_text

    if not offer.expires_at:
        return ''
    return local_time_text(SimpleNamespace(timezone=listing_timezone(offer.listing)), offer.expires_at)


def listing_timezone(listing) -> str:
    return listing.timezone or listing.place_timezone()


def enrich_offer(user, event: str, ctx: dict) -> dict:
    """Listing photo, asking price, the offer amount and who made it, as the reader reads it."""
    from marketplace.models import Offer, SaleListing

    offer = None
    if ctx.get('offer_id'):
        offer = Offer.objects.select_related('listing', 'listing__vehicle', 'buyer').filter(pk=ctx['offer_id']).first()
    listing = offer.listing if offer else SaleListing.objects.select_related('vehicle').filter(
        pk=ctx.get('listing_id')).first()
    if listing is None:
        return ctx
    out = dict(ctx)
    seller_side = user is not None and offer is not None and user.pk != offer.buyer_id
    out['side'] = 'seller' if seller_side else 'buyer'
    out['listing_title'] = out.get('listing_title') or listing.title
    out['listing_image'] = listing_image_url(listing)
    out['asking_price'] = money_text(listing.currency, listing.asking_price)
    out['listing_place'] = ', '.join(x for x in (listing.city, listing.state) if x)
    out['currency'] = listing.currency
    make = {'make': listing.make} if listing.make else {}
    out['similar_path'] = '/buy?' + urlencode(make) if make else '/buy'
    if offer is not None:
        amount = money_text(offer.currency, offer.amount)
        out['amount'] = out.get('amount') or str(offer.amount)
        out['made_by'] = offer.made_by
        buyer_first = (offer.buyer.first_name or '').strip()
        if offer.made_by == Offer.Party.SELLER:
            who = 'your counter-offer' if seller_side else 'from the seller'
        else:
            who = f'from {buyer_first}' if seller_side and buyer_first else ('from the buyer' if seller_side else 'your offer')
        out['offer_label'] = 'Counter-offer' if offer.made_by == Offer.Party.SELLER else 'Offer'
        out['offer_line'] = f'{amount}, {who}'
        if seller_side and buyer_first and not ctx.get('buyer_name'):
            out['buyer_name'] = buyer_first
        if offer.status == Offer.Status.PENDING:
            out['expires_text'] = _expires_text(offer)
    return out


LISTING_EVENTS = frozenset({'listing_hidden', 'listing_restored'})


def enrich_listing(user, ctx: dict) -> dict:
    """A hidden or shown-again car or sale listing: its photo and name for its owner. No trip, times or amounts."""
    from assets.models import Vehicle
    from marketplace.models import SaleListing

    out = dict(ctx)
    if user is None:
        return out
    if ctx.get('vehicle_id'):
        car = Vehicle.objects.filter(pk=ctx['vehicle_id'], organization__owner=user).first()
        if car is not None:
            out['card_title'] = car.name
            out['card_image'] = vehicle_image_url(car)
    elif ctx.get('sale_listing_id'):
        listing = SaleListing.objects.select_related('vehicle').filter(
            pk=ctx['sale_listing_id'], organization__owner=user).first()
        if listing is not None:
            out['card_title'] = listing.title
            out['card_image'] = listing_image_url(listing)
    return out


def enrich(user, event: str, ctx: dict) -> dict:
    """The context plus the car photo, the times and, only when allowed, the address; or the listing and offer; or
    the cars of a saved search."""
    if event == 'saved_search_match' and ctx.get('saved_search_id'):
        from marketplace.models import SavedSearch

        saved = SavedSearch.objects.filter(pk=ctx['saved_search_id'], user=user).first() if user else None
        if saved is None:
            return ctx
        out = dict(ctx)
        out['path'] = saved_search_path(saved)
        out['cars'] = ctx.get('cars') or saved_search_cars(saved, since=None)
        out['unsubscribe_url'] = unsubscribe_url(saved.pk)
        return out
    if event.startswith('offer_') and (ctx.get('offer_id') or ctx.get('listing_id')):
        return enrich_offer(user, event, ctx)
    if event in LISTING_EVENTS:
        return enrich_listing(user, ctx)
    booking_id = ctx.get('booking_id')
    if not booking_id or user is None:
        return ctx
    from bookings.models import Booking
    from bookings.services import local_day, local_time_text
    from vrcrides.timezones import timezone_label

    booking = Booking.objects.select_related('vehicle__organization', 'user').filter(pk=booking_id).first()
    if booking is None:
        return ctx
    vehicle = booking.vehicle
    org = vehicle.organization
    is_renter = booking.user_id == user.pk
    is_owner = bool(org and org.owner_id == user.pk)
    is_admin = getattr(user, 'role', '') == 'admin' and event == 'admin_alert'
    if not (is_renter or is_owner or is_admin):
        return ctx
    out = dict(ctx)
    out['vehicle_name'] = out.get('vehicle_name') or vehicle.name
    out['vehicle_image'] = out.get('vehicle_image') or vehicle_image_url(vehicle)
    out['pickup_text'] = local_time_text(vehicle, booking.start_at)
    out['return_text'] = local_time_text(vehicle, booking.end_at)
    out['zone_label'] = timezone_label(vehicle.timezone or 'UTC')
    out['start_date'] = local_day(vehicle, booking.start_at)
    out['end_date'] = local_day(vehicle, booking.end_at)
    out['range'] = ''
    out['distance_unit'] = getattr(vehicle, 'distance_unit', 'mi') or 'mi'
    if not out.get('deadline') and booking.expires_at:
        out['deadline'] = local_time_text(vehicle, booking.expires_at)
    if ctx.get('answer_due'):
        from django.utils.dateparse import parse_datetime

        due = parse_datetime(str(ctx['answer_due']))
        if due is not None:
            out['answer_due_text'] = local_time_text(vehicle, due)
    if not out.get('amount'):
        out['amount'] = str(booking.total_amount)
        out['currency'] = booking.currency
    if is_admin:
        renter = booking.user
        name = f'{renter.first_name} {renter.last_name}'.strip() if renter else ''
        out['renter_name'] = name or 'Guest renter'
        if booking.expires_at and booking.status in (Booking.Status.HELD, Booking.Status.REQUESTED):
            out['deadline_row'] = local_time_text(vehicle, booking.expires_at)
        return out
    if is_renter and event in TOTAL_EVENTS:
        out['facts_total'] = money_text(booking.currency, booking.total_amount)
    live = booking.status in (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS)
    if event in ADDRESS_EVENTS and live:
        out['address'] = address_text(vehicle)
        out['pickup_notes'] = (vehicle.pickup_instructions or '').strip()[:500]
    if event == 'payment_succeeded' and 'was_held' not in out:
        out['was_held'] = held_before_charge(booking)
    if is_renter and event in ENDED_TAGS and 'cars' not in out:
        out['cars'], out['alternatives_path'] = alternatives(booking)
    return out


def held_before_charge(booking) -> bool:
    """True when the renter was told their card was held and waited (an approval or a document check) before the
    charge; False when the card was charged straight away."""
    from .models import NotificationTask

    return NotificationTask.objects.filter(user_id=booking.user_id, payload__event='booking_held',
                                           payload__context__booking_id=booking.id).exists()
