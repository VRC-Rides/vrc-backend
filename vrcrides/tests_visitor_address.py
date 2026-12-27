"""Rate limits per real visitor: the website's server passes the visitor's address with a private
key, and the API trusts that address only with the key. Everyone else is limited by their own address."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle

KEY = 'k' * 48
SEARCH = '/api/vehicles/'


def visitor(ip, key=KEY):
    return {'HTTP_X_VRC_VISITOR_IP': ip, 'HTTP_X_VRC_VISITOR_KEY': key}


@override_settings(VISITOR_FORWARD_SECRET=KEY)
class VisitorAddressTests(APITestCase):
    def setUp(self):
        cache.clear()
        rates = patch.dict(AnonRateThrottle.THROTTLE_RATES, {'anon': '3/min', 'anon_web': '3/min'})
        rates.start()
        self.addCleanup(rates.stop)

    def get(self, **meta):
        return self.client.get(SEARCH, REMOTE_ADDR='10.0.0.5', **meta).status_code

    def test_each_visitor_gets_their_own_limit_through_the_website(self):
        for _ in range(3):
            self.assertEqual(self.get(**visitor('198.51.100.1')), 200)
        self.assertEqual(self.get(**visitor('198.51.100.1')), 429)
        for ip in ('198.51.100.2', '2001:db8::7'):
            self.assertEqual(self.get(**visitor(ip)), 200)

    def test_pages_from_the_website_get_a_roomier_limit_than_direct_calls(self):
        # One person opening many search tabs: each page makes a couple of API calls.
        with patch.dict(AnonRateThrottle.THROTTLE_RATES, {'anon': '2/min', 'anon_web': '5/min'}):
            self.assertEqual([self.get(**visitor('198.51.100.1')) for _ in range(6)], [200] * 5 + [429])
            # The same address calling the API directly keeps the tighter limit.
            direct = [self.client.get(SEARCH, REMOTE_ADDR='198.51.100.1').status_code for _ in range(3)]
            self.assertEqual(direct, [200, 200, 429])

    def test_an_address_without_the_key_is_ignored(self):
        for n in range(3):
            self.assertEqual(self.get(**visitor(f'198.51.100.{n + 10}', key='wrong')), 200)
        self.assertEqual(self.get(**visitor('198.51.100.99', key='wrong')), 429)
        self.assertEqual(self.get(HTTP_X_VRC_VISITOR_IP='198.51.100.98'), 429)

    def test_a_faked_forwarded_for_header_does_not_get_around_the_limit(self):
        # Behind one proxy (staging), the address the proxy adds is the one that counts.
        with override_settings(REST_FRAMEWORK={**_rf(), 'NUM_PROXIES': 1}):
            for n in range(3):
                code = self.client.get(SEARCH, REMOTE_ADDR='10.0.0.9',
                                       HTTP_X_FORWARDED_FOR=f'203.0.113.{n}, 192.0.2.50').status_code
                self.assertEqual(code, 200)
            code = self.client.get(SEARCH, REMOTE_ADDR='10.0.0.9',
                                   HTTP_X_FORWARDED_FOR='203.0.113.77, 192.0.2.50').status_code
            self.assertEqual(code, 429)

    def test_a_value_that_is_not_an_address_is_ignored(self):
        for _ in range(3):
            self.assertEqual(self.get(**visitor('not-an-ip')), 200)
        self.assertEqual(self.get(**visitor('198.51.100.1, 198.51.100.2')), 429)

    @override_settings(VISITOR_FORWARD_SECRET='')
    def test_no_key_configured_means_no_address_is_trusted(self):
        for n in range(3):
            self.assertEqual(self.get(**visitor(f'198.51.100.{n}', key='')), 200)
        self.assertEqual(self.get(**visitor('198.51.100.50', key='')), 429)

    @override_settings(VISITOR_FORWARD_SECRET='short')
    def test_a_short_key_is_never_trusted(self):
        for n in range(3):
            self.assertEqual(self.get(**visitor(f'198.51.100.{n}', key='short')), 200)
        self.assertEqual(self.get(**visitor('198.51.100.50', key='short')), 429)

    def test_the_key_never_reaches_the_views(self):
        from django.http import HttpRequest

        from vrcrides.middleware import VisitorAddressMiddleware

        seen = {}

        def view(request: HttpRequest):
            seen.update(request.META)
            return None

        request = HttpRequest()
        request.META.update({'REMOTE_ADDR': '10.0.0.5', 'HTTP_X_FORWARDED_FOR': '10.0.0.4',
                             **visitor('198.51.100.1')})
        VisitorAddressMiddleware(view)(request)
        self.assertNotIn('HTTP_X_VRC_VISITOR_KEY', seen)
        self.assertNotIn('HTTP_X_VRC_VISITOR_IP', seen)
        self.assertEqual(seen['REMOTE_ADDR'], '198.51.100.1')
        self.assertEqual(seen['HTTP_X_FORWARDED_FOR'], '198.51.100.1')

    def test_sign_in_is_still_limited_per_visitor(self):
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'auth_login': '2/min'}):
            body = {'email': 'nobody@example.com', 'password': 'wrong-password'}
            codes = [self.client.post('/api/auth/login/', body, format='json', REMOTE_ADDR='10.0.0.5',
                                      **visitor('198.51.100.1')).status_code for _ in range(3)]
            self.assertEqual(codes[-1], 429, codes)
            other = self.client.post('/api/auth/login/', body, format='json', REMOTE_ADDR='10.0.0.5',
                                     **visitor('198.51.100.2')).status_code
            self.assertNotEqual(other, 429)


def _rf():
    from django.conf import settings

    return dict(settings.REST_FRAMEWORK)
