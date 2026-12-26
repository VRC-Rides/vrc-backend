"""Staging gate and search-engine opt-out.

On staging (ENVIRONMENT != production with STAGING_ACCESS_KEY set) every request except
health checks, Stripe webhooks, the Django admin, CORS preflight and robots.txt must carry
`X-Staging-Key: <STAGING_ACCESS_KEY>`; anything else gets a bare 404, so the API looks
like nothing is there. Outside production every response says noindex.
"""

import hmac

from django.conf import settings
from django.http import HttpResponseNotFound

from vrcrides.throttling import VIA_WEBSITE_META

# /admin/ has its own login and is used from a browser, which cannot send the header.
OPEN_PREFIXES = ('/health/', '/api/webhooks/', '/robots.txt', '/admin/')


class StagingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        key = getattr(settings, 'STAGING_ACCESS_KEY', '')
        production = getattr(settings, 'ENVIRONMENT', 'production') == 'production'
        if key and not production and request.method != 'OPTIONS' and not request.path.startswith(OPEN_PREFIXES):
            given = request.headers.get('X-Staging-Key', '')
            if not hmac.compare_digest(given.encode(), key.encode()):
                return HttpResponseNotFound()
        response = self.get_response(request)
        if not production:
            response['X-Robots-Tag'] = 'noindex, nofollow'
        return response


# The website's server renders pages for many visitors from one address. It passes each visitor's
# address in X-VRC-Visitor-IP together with X-VRC-Visitor-Key (VISITOR_FORWARD_SECRET, shared only
# between the web server and the API). With the right key, rate limits and logs count that visitor;
# without it the header is ignored, so nobody can pick their own address. Both headers are removed
# before any view runs.
VISITOR_IP_META = 'HTTP_X_VRC_VISITOR_IP'
VISITOR_KEY_META = 'HTTP_X_VRC_VISITOR_KEY'
MIN_SECRET_LENGTH = 32


def trusted_visitor_address(meta) -> str | None:
    import ipaddress

    secret = getattr(settings, 'VISITOR_FORWARD_SECRET', '') or ''
    given = meta.get(VISITOR_KEY_META, '')
    if len(secret) < MIN_SECRET_LENGTH or not given:
        return None
    if not hmac.compare_digest(given.encode(), secret.encode()):
        return None
    try:
        return str(ipaddress.ip_address(meta.get(VISITOR_IP_META, '').strip()))
    except ValueError:
        return None


class VisitorAddressMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        address = trusted_visitor_address(request.META)
        request.META.pop(VISITOR_KEY_META, None)
        request.META.pop(VISITOR_IP_META, None)
        if address:
            # DRF's throttles read X-Forwarded-For (NUM_PROXIES) or REMOTE_ADDR: set both.
            request.META['REMOTE_ADDR'] = address
            request.META['HTTP_X_FORWARDED_FOR'] = address
            request.META[VIA_WEBSITE_META] = True
        return self.get_response(request)
