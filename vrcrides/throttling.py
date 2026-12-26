"""The default anonymous rate limit, with its own allowance for pages the website renders.

A person opening many search pages at once makes a couple of API calls per page through the web
server. Those calls carry the visitor's address with the web server's key (VisitorAddressMiddleware)
and count against `anon_web`, per visitor. Direct calls to the API keep the tighter `anon` limit."""

from rest_framework import throttling

VIA_WEBSITE_META = 'vrc.visitor_via_website'


class AnonRateThrottle(throttling.AnonRateThrottle):
    def allow_request(self, request, view):
        if request.META.get(VIA_WEBSITE_META):
            self.scope = 'anon_web'
            self.rate = self.get_rate()
            self.num_requests, self.duration = self.parse_rate(self.rate)
        return super().allow_request(request, view)
