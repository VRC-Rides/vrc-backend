"""Facts for an email, read from the booking when the email is sent (never stored with the notification).

Reading at sending time means the address follows the booking's state at that moment: an email that waits in a queue
cannot carry the pickup address of a booking that has since been canceled."""

from django.conf import settings

from .emails import ADDRESS_EVENTS, TOTAL_EVENTS, money_text


def _absolute(url: str) -> str:
    if not url or url.startswith(('http://', 'https://')):
        return url or ''
    base = (getattr(settings, 'PUBLIC_API_URL', '') or getattr(settings, 'FRONTEND_BASE_URL', '')).rstrip('/')
    return f"{base}/{url.lstrip('/')}"


def vehicle_image_url(vehicle) -> str:
    """Absolute URL of the car's first photo, medium size ('' when it has none)."""
    from vrcrides.imaging import image_urls

    image = vehicle.images.order_by('position', 'id').first()
    if image is None or not image.image:
        return ''
    urls = image_urls(image.image, image.versions, lambda name: image.image.storage.url(name))
    return _absolute(urls['medium'])


def address_text(vehicle) -> str:
    parts = [vehicle.address_line, vehicle.city, ' '.join(x for x in (vehicle.state, vehicle.postal_code) if x)]
    return ', '.join(p for p in parts if p)


def enrich(user, event: str, ctx: dict) -> dict:
    """The context plus the car photo, the times and, only when allowed, the address."""
    booking_id = ctx.get('booking_id')
    if not booking_id or user is None:
        return ctx
    from bookings.models import Booking
    from bookings.services import local_time_text

    booking = Booking.objects.select_related('vehicle__organization').filter(pk=booking_id).first()
    if booking is None:
        return ctx
    vehicle = booking.vehicle
    org = vehicle.organization
    is_renter = booking.user_id == user.pk
    is_owner = bool(org and org.owner_id == user.pk)
    if not (is_renter or is_owner):
        return ctx
    out = dict(ctx)
    out['vehicle_name'] = out.get('vehicle_name') or vehicle.name
    out['vehicle_image'] = out.get('vehicle_image') or vehicle_image_url(vehicle)
    out['pickup_text'] = local_time_text(vehicle, booking.start_at)
    out['return_text'] = local_time_text(vehicle, booking.end_at)
    if is_renter and event in TOTAL_EVENTS:
        out['facts_total'] = money_text(booking.currency, booking.total_amount)
    live = booking.status in (Booking.Status.CONFIRMED, Booking.Status.IN_PROGRESS)
    if event in ADDRESS_EVENTS and live:
        out['address'] = address_text(vehicle)
        out['pickup_notes'] = (vehicle.pickup_instructions or '').strip()[:500]
    return out
