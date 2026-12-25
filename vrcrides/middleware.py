"""Staging gate and search-engine opt-out.

On staging (ENVIRONMENT != production with STAGING_ACCESS_KEY set) every request except
health checks, Stripe webhooks, the Django admin, CORS preflight and robots.txt must carry
`X-Staging-Key: <STAGING_ACCESS_KEY>`; anything else gets a bare 404, so the API looks
like nothing is there. Outside production every response says noindex.
"""

import hmac

from django.conf import settings
from django.http import HttpResponseNotFound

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
