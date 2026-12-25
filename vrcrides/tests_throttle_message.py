"""Rate-limit replies are shown to people as-is, so they must read as plain words."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.exceptions import Throttled
from rest_framework.test import APIClient

from vrcrides.exceptions import throttle_message


class ThrottleMessageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def tearDown(self):
        cache.clear()

    def test_forgot_password_limit_reply_is_plain_words(self):
        for _ in range(5):
            self.assertEqual(self.client.post('/api/auth/password/forgot/', {'email': 'a@example.com'},
                                              format='json').status_code, 200)
        res = self.client.post('/api/auth/password/forgot/', {'email': 'a@example.com'}, format='json')
        self.assertEqual(res.status_code, 429)
        self.assertNotIn('throttled', res.data['detail'].lower())
        self.assertNotIn('seconds', res.data['detail'])
        self.assertTrue(res.data['detail'].startswith('Too many attempts.'), res.data['detail'])
        self.assertEqual(res.data['code'], 'throttled')
        self.assertIn('Retry-After', res)  # clients can still read the exact wait

    def test_wait_is_rounded_up_to_minutes_or_hours(self):
        self.assertEqual(throttle_message(None), 'Too many attempts. Please try again later.')
        self.assertEqual(throttle_message(5), 'Too many attempts. Please try again in 1 minute.')
        self.assertEqual(throttle_message(61), 'Too many attempts. Please try again in 2 minutes.')
        self.assertEqual(throttle_message(3353), 'Too many attempts. Please try again in 56 minutes.')
        self.assertEqual(throttle_message(3 * 3600), 'Too many attempts. Please try again in 3 hours.')

    def test_other_errors_are_unchanged(self):
        res = self.client.get('/api/auth/me/')
        self.assertEqual(res.status_code, 401)
        self.assertNotIn('Too many attempts', str(res.data))
        self.assertIsInstance(Throttled(wait=10).detail, str)
