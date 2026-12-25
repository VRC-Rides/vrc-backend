"""Forgot, reset and change password; other sessions signed out after a change."""

import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from rest_framework.test import APIClient, APITestCase

from accounts.models import User
from vrcrides.testing import make_user


def _reset_link(message):
    match = re.search(r'/reset-password\?uid=([\w-]+)&token=([\w-]+)', message.body)
    assert match, message.body
    return match.group(1), match.group(2)


class ImmediateEmailMixin:
    """Account emails go out on commit; tests run inside a transaction, so send them at once."""

    def setUp(self):
        super().setUp()
        cache.clear()
        patcher = patch('accounts.emails.transaction.on_commit', side_effect=lambda fn, *a, **k: fn())
        patcher.start()
        self.addCleanup(patcher.stop)


def _bearer(user, password='Pass@12345'):
    client = APIClient()
    tokens = client.post('/api/token/', {'email': user.email, 'password': password}, format='json').data
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {tokens["access"]}')
    return client, tokens


class ForgotPasswordTests(ImmediateEmailMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user('known@test.com')

    def test_same_answer_for_known_and_unknown_email(self):
        known = self.client.post('/api/auth/password/forgot/', {'email': 'known@test.com'}, format='json')
        unknown = self.client.post('/api/auth/password/forgot/', {'email': 'nobody@test.com'}, format='json')
        self.assertEqual(known.status_code, 200)
        self.assertEqual(unknown.status_code, 200)
        self.assertEqual(known.data, unknown.data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['known@test.com'])

    def test_email_is_case_insensitive(self):
        self.client.post('/api/auth/password/forgot/', {'email': 'KNOWN@test.com'}, format='json')
        self.assertEqual(len(mail.outbox), 1)

    def test_no_email_for_deactivated_account(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post('/api/auth/password/forgot/', {'email': 'known@test.com'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_link_is_not_stored_in_notification_records(self):
        from notifications.models import NotificationTask

        self.client.post('/api/auth/password/forgot/', {'email': 'known@test.com'}, format='json')
        uid, token = _reset_link(mail.outbox[0])
        for task in NotificationTask.objects.all():
            self.assertNotIn(token, str(task.payload))

    def test_rate_limited_per_client(self):
        codes = [self.client.post('/api/auth/password/forgot/', {'email': f'x{i}@test.com'}, format='json').status_code
                 for i in range(8)]
        self.assertIn(429, codes)

    def test_per_email_limit_sends_at_most_three_emails_per_hour_but_answers_the_same(self):
        for i in range(5):
            client = APIClient(REMOTE_ADDR=f'10.0.0.{i}')
            response = client.post('/api/auth/password/forgot/', {'email': 'known@test.com'}, format='json')
            self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 3)


class ResetPasswordTests(ImmediateEmailMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user('reset@test.com')
        self.client.post('/api/auth/password/forgot/', {'email': 'reset@test.com'}, format='json')
        self.uid, self.token = _reset_link(mail.outbox[0])

    def _reset(self, password='Brand-New-Pass-77', **overrides):
        body = {'uid': self.uid, 'token': self.token, 'new_password': password, **overrides}
        return APIClient().post('/api/auth/password/reset/', body, format='json')

    def test_reset_sets_new_password(self):
        response = self._reset()
        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Brand-New-Pass-77'))

    def test_link_is_single_use(self):
        self.assertEqual(self._reset().status_code, 200)
        second = self._reset(password='Another-Pass-88')
        self.assertEqual(second.status_code, 400)
        self.assertEqual(second.data['code'], 'invalid_link')

    def test_link_expires(self):
        from django.contrib.auth.tokens import default_token_generator

        with patch.object(default_token_generator, '_now', return_value=default_token_generator._now() + timedelta(hours=2)):
            response = self._reset()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['code'], 'invalid_link')

    def test_wrong_token_or_uid(self):
        self.assertEqual(self._reset(token='bad-token').data['code'], 'invalid_link')
        self.assertEqual(self._reset(uid='bm9wZQ').data['code'], 'invalid_link')

    def test_weak_password_rejected(self):
        response = self._reset(password='123')
        self.assertEqual(response.status_code, 400)
        self.assertIn('new_password', response.data)

    def test_reset_signs_out_every_session(self):
        mobile, tokens = _bearer(self.user)
        web = APIClient()
        web.post('/api/auth/login/', {'email': 'reset@test.com', 'password': 'Pass@12345'}, format='json')
        self.assertEqual(self._reset().status_code, 200)
        self.assertEqual(mobile.get('/api/auth/me/').status_code, 401)
        self.assertEqual(web.get('/api/auth/me/').status_code, 401)
        refresh = APIClient().post('/api/token/refresh/', {'refresh': tokens['refresh']}, format='json')
        self.assertEqual(refresh.status_code, 401)
        self.assertEqual(web.post('/api/auth/refresh/').status_code, 401)


class ChangePasswordTests(ImmediateEmailMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user('change@test.com')

    def test_web_change_keeps_this_session_and_signs_out_others(self):
        other, other_tokens = _bearer(self.user)
        web = APIClient(enforce_csrf_checks=False)
        web.post('/api/auth/login/', {'email': 'change@test.com', 'password': 'Pass@12345'}, format='json')
        response = web.post('/api/auth/password/change/',
                            {'current_password': 'Pass@12345', 'new_password': 'Fresh-Pass-2026'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn('access', response.data)  # web gets cookies, never tokens in the body
        self.assertIn('access', response.cookies)
        self.assertEqual(web.get('/api/auth/me/').status_code, 200)
        self.assertEqual(other.get('/api/auth/me/').status_code, 401)
        self.assertEqual(APIClient().post('/api/token/refresh/', {'refresh': other_tokens['refresh']},
                                          format='json').status_code, 401)

    def test_mobile_change_returns_new_tokens(self):
        mobile, _ = _bearer(self.user)
        response = mobile.post('/api/auth/password/change/',
                               {'current_password': 'Pass@12345', 'new_password': 'Fresh-Pass-2026'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(mobile.get('/api/auth/me/').status_code, 401)  # old token is dead
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION=f'Bearer {response.data["access"]}')
        self.assertEqual(fresh.get('/api/auth/me/').status_code, 200)
        refreshed = APIClient().post('/api/token/refresh/', {'refresh': response.data['refresh']}, format='json')
        self.assertEqual(refreshed.status_code, 200)

    def test_wrong_current_password(self):
        mobile, _ = _bearer(self.user)
        response = mobile.post('/api/auth/password/change/',
                               {'current_password': 'wrong', 'new_password': 'Fresh-Pass-2026'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('current_password', response.data)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('Pass@12345'))

    def test_weak_new_password(self):
        mobile, _ = _bearer(self.user)
        response = mobile.post('/api/auth/password/change/',
                               {'current_password': 'Pass@12345', 'new_password': 'abc'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('new_password', response.data)

    def test_requires_sign_in(self):
        response = APIClient().post('/api/auth/password/change/',
                                    {'current_password': 'Pass@12345', 'new_password': 'Fresh-Pass-2026'}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_existing_tokens_without_version_claim_still_work_until_a_change(self):
        """Tokens issued before this release carry no session claim: they stay valid (no forced sign-out on deploy)."""
        from rest_framework_simplejwt.tokens import AccessToken

        legacy = AccessToken.for_user(self.user)
        legacy.payload.pop('sv', None)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {legacy}')
        self.assertEqual(client.get('/api/auth/me/').status_code, 200)
        User.objects.filter(pk=self.user.pk).update(session_version=1)
        self.assertEqual(client.get('/api/auth/me/').status_code, 401)

