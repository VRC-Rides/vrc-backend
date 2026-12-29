"""
`Authorization: Trip <token>`: a guest's private trip link as a credential.

It authenticates as the booking's hidden guest account, and only on that trip's endpoints (ALLOWED below). On any
other path the header is ignored, so the request is anonymous: selling, listing a car, offers, saved cars and other
trips need a real account. A path with a booking id must name the link's own booking.
"""

import re

from django.utils import timezone
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication, get_authorization_header

PREFIX = b'trip'

# (method set, pattern). {b} is the link's booking id; other ids are checked by each view's own queryset (the
# guest account owns nothing but this booking and its records).
ALLOWED = [
    ({'GET'}, r'^/api/guest/trip/$'),
    ({'POST'}, r'^/api/guest/trip/(replace|keep)/$'),
    ({'GET'}, r'^/api/bookings/{b}/$'),
    ({'GET'}, r'^/api/bookings/{b}/(cancel_preview|requirements|receipt|events|checks|reviews)/$'),
    ({'POST'}, r'^/api/bookings/{b}/(cancel|insurance|checks|reviews)/$'),
    ({'POST'}, r'^/api/bookings/{b}/(accept_difference|deposit_card)/$'),
    ({'POST'}, r'^/api/bookings/{b}/checks/\d+/correct/$'),
    # Claims are limited to the guest's own bookings by the view's queryset.
    ({'GET'}, r'^/api/damage-claims/\d+/$'),
    ({'POST'}, r'^/api/damage-claims/\d+/answer/$'),
    ({'GET'}, r'^/api/bookings/{b}/insurance/$'),
    ({'POST'}, r'^/api/payments/$'),
    ({'GET'}, r'^/api/payments/\d+/(status/)?$'),
    ({'POST'}, r'^/api/payments/\d+/test_pay/$'),
    ({'GET', 'POST'}, r'^/api/conversations/$'),
    ({'GET'}, r'^/api/conversations/\d+/$'),
    ({'GET', 'POST'}, r'^/api/conversations/\d+/messages/$'),
    ({'GET', 'POST'}, r'^/api/licenses/$'),
    ({'GET'}, r'^/api/licenses/me/$'),
    ({'POST'}, r'^/api/licenses/(resubmit|sample)/$'),
    ({'GET'}, r'^/api/booking-insurance/(\d+/)?$'),
    ({'GET'}, r'^/api/trip-photos/[a-z_]+/\d+/$'),
]


def allowed(method: str, path: str, booking_id: int) -> bool:
    for methods, pattern in ALLOWED:
        if method in methods and re.match(pattern.replace('{b}', str(booking_id)), path):
            return True
    return False


class TripAuth:
    """request.auth for a trip-link request."""

    def __init__(self, link):
        self.link = link
        self.booking_id = link.booking_id
        self.proven = link.proven


class TripLinkAuthentication(BaseAuthentication):
    keyword = 'Trip'

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != PREFIX:
            return None
        if len(parts) != 2:
            raise exceptions.AuthenticationFailed('Invalid trip link.')
        from .guest import find_link

        link = find_link(parts[1].decode('ascii', 'ignore'))
        if link is None:
            raise exceptions.AuthenticationFailed('This trip link has expired or was replaced. Ask for a new one.')
        if not allowed(request.method, request.path, link.booking_id):
            return None  # anonymous here: everything else needs an account
        type(link).objects.filter(pk=link.pk).update(last_used_at=timezone.now())
        return link.booking.user, TripAuth(link)

    def authenticate_header(self, request):
        return self.keyword
