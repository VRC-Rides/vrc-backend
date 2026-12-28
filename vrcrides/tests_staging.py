"""Staging (the QA site): open to everyone, hidden from search engines, test keys only.

An access key is optional: when STAGING_ACCESS_KEY is set the API asks for it (StagingGateTests);
the QA site runs without one (StagingOpenTests)."""

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient


@override_settings(ENVIRONMENT='staging', STAGING_ACCESS_KEY='let-me-in')
class StagingGateTests(TestCase):
    def test_api_needs_the_access_key(self):
        self.assertEqual(APIClient().get('/api/vehicles/').status_code, 404)
        self.assertEqual(APIClient().get('/api/vehicles/', HTTP_X_STAGING_KEY='wrong').status_code, 404)
        self.assertEqual(APIClient().get('/api/vehicles/', HTTP_X_STAGING_KEY='let-me-in').status_code, 200)

    def test_preflight_health_and_webhooks_stay_open(self):
        self.assertNotEqual(APIClient().options('/api/vehicles/').status_code, 404)
        self.assertEqual(APIClient().get('/health/live/').status_code, 200)
        response = APIClient().post('/api/webhooks/stripe/', data='{}', content_type='application/json')
        self.assertNotEqual(response.status_code, 404)  # reaches the webhook (signature check rejects it)

    def test_admin_has_its_own_login(self):
        self.assertEqual(APIClient().get('/admin/login/').status_code, 200)

    def test_every_response_says_noindex_and_robots_disallows_all(self):
        response = APIClient().get('/health/live/')
        self.assertEqual(response['X-Robots-Tag'], 'noindex, nofollow')
        robots = APIClient().get('/robots.txt')
        self.assertEqual(robots.status_code, 200)
        self.assertIn('Disallow: /', robots.content.decode())


@override_settings(ENVIRONMENT='staging', STAGING_ACCESS_KEY='')
class StagingOpenTests(TestCase):
    def test_api_works_for_normal_visitors_without_a_key(self):
        response = APIClient().get('/api/vehicles/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Robots-Tag'], 'noindex, nofollow')

    def test_private_pages_still_need_a_login(self):
        self.assertIn(APIClient().get('/api/auth/me/').status_code, (401, 403))
        self.assertIn(APIClient().get('/api/bookings/').status_code, (401, 403))


@override_settings(ENVIRONMENT='production', STAGING_ACCESS_KEY='')
class ProductionUnaffectedTests(TestCase):
    def test_no_gate_and_no_noindex(self):
        response = APIClient().get('/api/vehicles/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('X-Robots-Tag', response)


class TestKeysOnlyTests(SimpleTestCase):
    def test_staging_refuses_live_keys(self):
        from vrcrides.environment import check_environment

        with self.assertRaises(ImproperlyConfigured):
            check_environment(environment='staging', stripe_secret_key='sk_live_123', stripe_publishable_key='pk_test_1',
                              debug=False)
        with self.assertRaises(ImproperlyConfigured):
            check_environment(environment='staging', stripe_secret_key='sk_test_1', stripe_publishable_key='pk_live_1',
                              debug=False)

    def test_staging_needs_debug_off_but_no_access_key(self):
        from vrcrides.environment import check_environment

        with self.assertRaises(ImproperlyConfigured):
            check_environment(environment='staging', stripe_secret_key='sk_test_1', stripe_publishable_key='pk_test_1',
                              debug=True)
        check_environment(environment='staging', stripe_secret_key='sk_test_1', stripe_publishable_key='pk_test_1',
                          debug=False)

    def test_accounts_are_confirmed_automatically_only_on_test_sites(self):
        from vrcrides.environment import check_environment

        check_environment(environment='staging', stripe_secret_key='sk_test_1', stripe_publishable_key='pk_test_1',
                          debug=False, auto_verify_email=True)
        for env in ('production', 'prod', 'live', ''):
            with self.subTest(env=env), self.assertRaises(ImproperlyConfigured):
                check_environment(environment=env, stripe_secret_key='', stripe_publishable_key='',
                                  debug=False, auto_verify_email=True)

    def test_other_environments_are_not_checked_here(self):
        from vrcrides.environment import check_environment

        check_environment(environment='development', stripe_secret_key='', stripe_publishable_key='', debug=True)


class ImageContentsTests(SimpleTestCase):
    """Images are built from this folder; uploaded documents and secrets must never be copied in."""

    def test_dockerignore_excludes_private_uploads_and_env(self):
        from django.conf import settings
        lines = {line.strip() for line in (settings.BASE_DIR / '.dockerignore').read_text().splitlines()}
        for entry in ('private_media/', 'media/', '.env'):
            self.assertIn(entry, lines)
