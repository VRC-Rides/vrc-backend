"""
Launch hardening (each test failed on the code before its fix).

1. Exactly one Celery Beat service is deployed; every scheduled job records a
   heartbeat, and admins are alerted (once) when jobs stop running.
8. Cookie-authenticated writes need a CSRF token; Bearer-token clients (mobile),
   login and Stripe webhooks are unaffected.
"""

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from vrcrides.testing import make_user


class SchedulerTests(TestCase):
    def test_compose_runs_exactly_one_beat(self):
        compose = (Path(settings.BASE_DIR) / 'docker-compose.yml').read_text(encoding='utf-8')
        self.assertEqual(compose.count('celery -A vrcrides beat'), 1)

    def test_scheduled_task_records_heartbeat(self):
        from adminops.models import ScheduledJobRun
        from bookings.tasks import expire_bookings

        expire_bookings.apply()
        run = ScheduledJobRun.objects.get(name='bookings.tasks.expire_bookings')
        self.assertGreater(run.last_run_at, timezone.now() - timedelta(minutes=1))

    def test_stale_jobs_alert_admins_once_and_fail_health_check(self):
        from adminops.models import ScheduledJobRun
        from adminops.scheduler import check_scheduled_jobs

        names = sorted({e['task'] for e in settings.CELERY_BEAT_SCHEDULE.values()})
        for name in names:
            ScheduledJobRun.objects.create(name=name, last_run_at=timezone.now())
        self.assertEqual(self.client.get('/health/jobs/').status_code, 200)

        ScheduledJobRun.objects.filter(name='bookings.tasks.expire_bookings').update(
            last_run_at=timezone.now() - timedelta(hours=2))
        with patch('adminops.scheduler.alert_admins') as alert:
            self.assertEqual(check_scheduled_jobs(), ['bookings.tasks.expire_bookings'])
            check_scheduled_jobs()  # no second email for the same outage
        alert.assert_called_once()
        self.assertEqual(self.client.get('/health/jobs/').status_code, 503)

    def test_readiness_probe_runs_the_job_check(self):
        with patch('vrcrides.views.check_scheduled_jobs_throttled') as check:
            self.assertEqual(self.client.get('/health/ready/').status_code, 200)
        check.assert_called_once()


class CsrfTests(TestCase):
    def setUp(self):
        cache.clear()  # sign-in rate limits are shared across tests in one process
        self.user = make_user(email='csrf@example.com', password='Pass@12345')
        self.client = APIClient(enforce_csrf_checks=True)

    def _login(self):
        res = self.client.post(reverse('auth_login'), {'email': 'csrf@example.com', 'password': 'Pass@12345'},
                               format='json')
        self.assertEqual(res.status_code, 200, res.data)  # login itself needs no token

    def test_cookie_write_without_token_is_rejected(self):
        self._login()
        res = self.client.post(reverse('booking-list'), {}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertIn('CSRF', str(res.data))

    def test_cookie_write_with_token_is_accepted(self):
        self._login()
        token = self.client.get(reverse('auth_csrf')).data['csrfToken']
        res = self.client.post(reverse('booking-list'), {}, format='json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(res.status_code, 400)  # reached validation, not blocked

    def test_cookie_reads_need_no_token(self):
        self._login()
        self.assertEqual(self.client.get(reverse('auth_me')).status_code, 200)

    def test_bearer_token_clients_need_no_token(self):
        from rest_framework_simplejwt.tokens import RefreshToken

        bearer = APIClient(enforce_csrf_checks=True)
        token = str(RefreshToken.for_user(self.user).access_token)
        res = bearer.post(reverse('booking-list'), {}, format='json', HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(res.status_code, 400)

    def test_stripe_webhook_needs_no_token_even_with_a_cookie(self):
        self._login()
        event = {'id': 'evt_csrf', 'type': 'ping', 'data': {'object': {}}}
        with patch('payments.views._verify_stripe_event', return_value=event):
            res = self.client.post(reverse('stripe_webhook'), data=b'{}', content_type='application/json',
                                   HTTP_STRIPE_SIGNATURE='t=1,v1=x')
        self.assertEqual(res.status_code, 200)

    def test_web_origin_is_trusted_for_csrf(self):
        for origin in settings.CORS_ALLOWED_ORIGINS:
            self.assertIn(origin, settings.CSRF_TRUSTED_ORIGINS)

    def test_preflight_allows_the_headers_the_web_sends(self):
        origin = settings.CORS_ALLOWED_ORIGINS[0]
        res = self.client.options(reverse('payment-list'), HTTP_ORIGIN=origin,
                                  HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
                                  HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type, idempotency-key, x-csrftoken')
        allowed = res.headers.get('Access-Control-Allow-Headers', '').lower()
        for header in ('idempotency-key', 'x-csrftoken'):
            self.assertIn(header, allowed)
