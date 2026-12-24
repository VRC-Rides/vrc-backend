"""Owner onboarding on Stripe Accounts v2: readiness, v2 account events, idempotent account
creation, the platform-refused case, stripe_connect_check, and the admin refunds API."""
import hashlib
import hmac
import io
import json
import time
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from adminops.models import AuditLog
from payments.connect import refresh_connect_accounts
from payments.models import OrganizationPaymentSettings, Refund
from payments.services import process_stripe_event
from vrcrides.access import personal_organization_for
from vrcrides.testing import StripeMixin, make_org, make_user, stripe_error

from .tests_stripe_real import Base

REFUSED = 'account_creation_losses_collector_unavailable'
LINKS = {'return_url': 'https://app.test/dashboard/payouts?stripe=return',
         'refresh_url': 'https://app.test/dashboard/payouts?stripe=refresh'}


def ready(**over):
    return {'transfers': 'active', 'payouts': 'active', 'requirements_status': 'none',
            'requirements_due': [], 'requirements_errors': False, **over}


def connection_error():
    import stripe

    return stripe.APIConnectionError('Network error: read timeout')


class OwnerMixin(StripeMixin):
    def setUp(self):
        super().setUp()
        self.owner = make_user(country='CA')
        self.org = personal_organization_for(self.owner)
        self.client.force_authenticate(self.owner)

    def onboard(self):
        return self.client.post(reverse('org-payouts-connect-onboarding', args=[self.org.id]), LINKS, format='json')

    def settings_obj(self):
        return OrganizationPaymentSettings.objects.get(organization=self.org)

    def status(self):
        res = self.client.get(reverse('org-payouts-detail', args=[self.org.id]))
        self.assertEqual(res.status_code, 200, res.data)
        return res.data


class ReadinessTests(OwnerMixin, APITestCase):
    def test_not_started_before_any_account(self):
        self.assertEqual(self.status()['onboarding_status'], 'not_started')

    def test_new_account_is_in_progress_and_link_is_v2_onboarding(self):
        res = self.onboard()
        self.assertEqual(res.status_code, 200, res.data)
        call = [kw for n, kw in self.stripe.calls if n == 'create_connected_account'][0]
        self.assertEqual(call['country'], 'CA')
        self.assertEqual(call['email'], self.owner.email)
        link = [kw for n, kw in self.stripe.calls if n == 'create_account_link'][0]
        self.assertEqual(link['use_case'], 'account_onboarding')
        self.assertEqual(self.status()['onboarding_status'], 'in_progress')
        self.assertFalse(self.status()['payouts_ready'])

    def test_return_from_onboarding_refreshes_from_stripe(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready()
        res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['onboarding_status'], 'ready')
        self.assertTrue(res.data['payouts_ready'])
        s = self.settings_obj()
        self.assertTrue(s.stripe_transfers_active and s.stripe_payouts_enabled and s.stripe_details_submitted)
        self.assertIsNotNone(s.stripe_status_checked_at)

    def test_unknown_status_is_not_ready(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        for unknown in (ready(payouts=None), ready(transfers='something_new'), ready(requirements_status=None)):
            self.stripe.accounts[account_id] = unknown
            res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
            self.assertFalse(res.data['payouts_ready'], unknown)
            self.assertNotEqual(res.data['onboarding_status'], 'ready')

    def test_past_due_or_rejected_details_need_action(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready(transfers='restricted', requirements_status='past_due',
                                                 requirements_due=['Bank account'])
        res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.assertEqual(res.data['onboarding_status'], 'action_needed')
        self.assertEqual(res.data['requirements_due'], ['Bank account'])
        self.stripe.accounts[account_id] = ready(transfers='pending', requirements_status='currently_due',
                                                 requirements_due=['ID document'], requirements_errors=True)
        res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.assertEqual(res.data['onboarding_status'], 'action_needed')

    def test_waiting_on_stripe_review_is_in_progress(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready(transfers='pending', payouts='pending',
                                                 requirements_status='currently_due', requirements_due=[])
        res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.assertEqual(res.data['onboarding_status'], 'in_progress')
        self.assertTrue(self.settings_obj().stripe_details_submitted)

    def test_submitted_owner_gets_account_update_link(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready(transfers='restricted', requirements_status='past_due',
                                                 requirements_due=[])
        self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.onboard()
        links = [kw for n, kw in self.stripe.calls if n == 'create_account_link']
        self.assertEqual(links[-1]['use_case'], 'account_update')

    def test_other_user_cannot_refresh(self):
        self.client.force_authenticate(make_user())
        res = self.client.post(reverse('org-payouts-refresh-status', args=[self.org.id]))
        self.assertEqual(res.status_code, 403)


class AccountEventTests(OwnerMixin, APITestCase):
    def test_v1_account_updated_rereads_stripe_and_ignores_payload(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready(payouts='pending')
        process_stripe_event({'id': 'evt_a', 'type': 'account.updated', 'data': {'object': {
            'id': account_id, 'payouts_enabled': True, 'details_submitted': True, 'capabilities': {'transfers': 'active'}}}})
        self.assertFalse(self.settings_obj().payouts_ready)
        self.stripe.accounts[account_id] = ready()
        process_stripe_event({'id': 'evt_b', 'type': 'account.updated', 'data': {'object': {'id': account_id}}})
        self.assertTrue(self.settings_obj().payouts_ready)

    def test_v1_account_updated_for_unknown_account_does_not_call_stripe(self):
        process_stripe_event({'id': 'evt_c', 'type': 'account.updated', 'data': {'object': {'id': 'acct_other'}}})
        self.assertEqual(self.stripe.count('retrieve_account'), 0)


THIN_SECRET = 'whsec_accounts_unit'
PLATFORM_SECRET = 'whsec_platform_unit'


def signed(body: dict, secret: str) -> tuple[bytes, str]:
    payload = json.dumps(body).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f'{ts}.'.encode() + payload, hashlib.sha256).hexdigest()
    return payload, f't={ts},v1={sig}'


def thin(event_id, event_type, account_id=None):
    body = {'id': event_id, 'object': 'v2.core.event', 'type': event_type, 'created': '2026-12-24T00:00:00.000Z',
            'livemode': False}
    if account_id:
        body['related_object'] = {'id': account_id, 'type': 'v2.core.account', 'url': f'/v2/core/accounts/{account_id}'}
    return body


@patch.dict('os.environ', {'STRIPE_ACCOUNTS_WEBHOOK_SECRET': THIN_SECRET, 'STRIPE_WEBHOOK_SECRET': PLATFORM_SECRET})
class ThinAccountWebhookTests(OwnerMixin, APITestCase):
    url = '/api/webhooks/stripe/accounts/'

    def post(self, body, secret=THIN_SECRET):
        payload, sig = signed(body, secret)
        return self.client.post(self.url, data=payload, content_type='application/json', HTTP_STRIPE_SIGNATURE=sig)

    def test_capability_event_refreshes_the_owner(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready()
        res = self.post(thin('evt_v2_1', 'v2.core.account[configuration.recipient].capability_status_updated',
                             account_id))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(self.settings_obj().payouts_ready)

    def test_requirements_event_refreshes_the_owner(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready(requirements_status='past_due', requirements_due=['Bank account'])
        self.assertEqual(self.post(thin('evt_v2_2', 'v2.core.account[requirements].updated', account_id)).status_code, 200)
        self.assertEqual(self.status()['onboarding_status'], 'action_needed')

    def test_account_link_returned_event_fetches_the_account_id(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready()
        self.stripe.event_accounts['evt_v2_3'] = account_id
        self.assertEqual(self.post(thin('evt_v2_3', 'v2.core.account_link.returned')).status_code, 200)
        self.assertTrue(self.settings_obj().payouts_ready)

    def test_wrong_or_platform_secret_is_rejected(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready()
        body = thin('evt_v2_4', 'v2.core.account.updated', account_id)
        self.assertIn(self.post(body, PLATFORM_SECRET).status_code, (401, 403))
        self.assertIn(self.post(body, 'whsec_wrong').status_code, (401, 403))
        self.assertFalse(self.settings_obj().payouts_ready)

    def test_duplicate_event_is_processed_once(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.accounts[account_id] = ready()
        body = thin('evt_v2_5', 'v2.core.account.updated', account_id)
        self.post(body)
        before = self.stripe.count('retrieve_account')
        self.assertEqual(self.post(body).status_code, 200)
        self.assertEqual(self.stripe.count('retrieve_account'), before)

    def test_stripe_failure_returns_500_so_stripe_redelivers(self):
        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.retrieve_account_error = connection_error()
        self.assertEqual(self.post(thin('evt_v2_6', 'v2.core.account.updated', account_id)).status_code, 500)
        self.stripe.retrieve_account_error = None
        self.stripe.accounts[account_id] = ready()
        self.assertEqual(self.post(thin('evt_v2_6', 'v2.core.account.updated', account_id)).status_code, 200)
        self.assertTrue(self.settings_obj().payouts_ready)


class ScheduledRefreshTests(StripeMixin, TestCase):
    def test_beat_runs_the_refresh(self):
        from django.conf import settings

        tasks = {entry['task'] for entry in settings.CELERY_BEAT_SCHEDULE.values()}
        self.assertIn('payments.tasks.refresh_connect_accounts', tasks)

    def test_refresh_updates_not_ready_and_stale_owners_only(self):
        waiting = make_org(make_user(), payouts=False)
        OrganizationPaymentSettings.objects.filter(organization=waiting).update(stripe_account_id='acct_wait')
        fresh = make_org(make_user())  # ready and checked just now: skipped
        OrganizationPaymentSettings.objects.filter(organization=fresh).update(stripe_status_checked_at=timezone.now())
        stale = make_org(make_user())  # ready, last checked 2 days ago: re-read
        OrganizationPaymentSettings.objects.filter(organization=stale).update(
            stripe_status_checked_at=timezone.now() - timedelta(days=2))
        self.stripe.accounts['acct_wait'] = ready()
        self.stripe.accounts[f'acct_{stale.id}'] = ready(transfers='restricted')
        from payments.tasks import refresh_connect_accounts as task

        task()
        self.assertTrue(waiting.payment_settings.__class__.objects.get(organization=waiting).payouts_ready)
        self.assertFalse(OrganizationPaymentSettings.objects.get(organization=stale).payouts_ready)
        read = [kw['account_id'] for n, kw in self.stripe.calls if n == 'retrieve_account']
        self.assertNotIn(f'acct_{fresh.id}', read)

    def test_command_refreshes_everyone_and_reports(self):
        org = make_org(make_user())
        self.stripe.accounts[f'acct_{org.id}'] = ready()
        out = io.StringIO()
        call_command('refresh_connect_accounts', stdout=out)
        self.assertIn('Ready: 1.', out.getvalue())

    def test_failed_read_keeps_last_known_state(self):
        org = make_org(make_user())
        self.stripe.retrieve_account_error = connection_error()
        self.assertEqual(refresh_connect_accounts(), {'ready': 0, 'not_ready': 0, 'failed': 1})
        self.assertTrue(OrganizationPaymentSettings.objects.get(organization=org).payouts_ready)


class OnboardingIdempotencyTests(OwnerMixin, APITestCase):
    def keys(self):
        return self.stripe.keys('create_connected_account')

    def test_no_response_keeps_the_same_key_and_one_account(self):
        self.stripe.account_lost_response = True  # created at Stripe, answer lost
        res = self.onboard()
        self.assertEqual(res.status_code, 502, res.data)
        self.assertEqual(self.settings_obj().stripe_account_id, '')
        self.assertEqual(self.onboard().status_code, 200)
        self.assertEqual(self.keys(), [f'connect-account-{self.org.id}-CA'] * 2)
        self.assertEqual(len(self.stripe.accounts), 1)
        self.assertEqual(self.settings_obj().stripe_account_id, list(self.stripe.accounts)[0])

    def test_409_in_progress_keeps_the_same_key(self):
        self.stripe.account_error = stripe_error('in progress', 409)
        self.onboard()
        self.stripe.account_error = None
        self.onboard()
        self.assertEqual(self.keys(), [f'connect-account-{self.org.id}-CA'] * 2)

    def test_definite_error_uses_a_new_key(self):
        self.stripe.account_error = stripe_error('contact_email is invalid', 400)
        self.assertEqual(self.onboard().status_code, 502)
        self.stripe.account_error = None
        self.assertEqual(self.onboard().status_code, 200)
        self.assertEqual(self.keys(), [f'connect-account-{self.org.id}-CA', f'connect-account-{self.org.id}-CA-v1'])
        self.assertEqual(len(self.stripe.accounts), 1)

    def test_existing_account_is_never_created_again(self):
        self.onboard()
        self.onboard()
        self.assertEqual(self.stripe.count('create_connected_account'), 1)
        self.assertEqual(self.stripe.count('create_account_link'), 2)

    def test_account_saved_even_if_the_link_fails(self):
        self.stripe.account_link_error = connection_error()
        self.assertEqual(self.onboard().status_code, 502)
        account_id = self.settings_obj().stripe_account_id
        self.assertTrue(account_id)
        self.stripe.account_link_error = None
        self.assertEqual(self.onboard().status_code, 200)
        self.assertEqual(self.stripe.count('create_connected_account'), 1)

    def test_owner_without_email_gets_a_clear_error(self):
        self.owner.email = ''
        self.owner.save(update_fields=['email'])
        self.client.force_authenticate(self.owner)
        res = self.onboard()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.stripe.count('create_connected_account'), 0)


class PlatformRefusedTests(OwnerMixin, APITestCase):
    def refuse(self):
        import stripe

        self.stripe.account_error = stripe.InvalidRequestError(
            'You tried to create a connected account with your platform as the losses collector.', None,
            code=REFUSED, http_status=400, headers={'request-id': 'req_unit_1'})

    def alerts(self):
        return AuditLog.objects.filter(action__startswith='alert: Owner payout setup refused')

    def test_owner_sees_temporarily_unavailable_not_500(self):
        self.refuse()
        res = self.onboard()
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.data['detail'], 'Payout setup is temporarily unavailable')
        self.assertEqual(res.data['code'], 'payout_setup_unavailable')
        self.assertEqual(self.status()['onboarding_status'], 'unavailable')

    def test_admins_alerted_once_with_code_and_request_id(self):
        make_user(admin=True)
        self.refuse()
        self.onboard()
        self.onboard()
        other = make_user(country='US')
        self.client.force_authenticate(other)
        self.client.post(reverse('org-payouts-connect-onboarding', args=[personal_organization_for(other).id]),
                         LINKS, format='json')
        self.assertEqual(self.alerts().count(), 1)
        meta = self.alerts().get().metadata
        self.assertEqual(meta['code'], REFUSED)
        self.assertEqual(meta['request_id'], 'req_unit_1')

    def test_refusal_does_not_bump_the_key_beyond_need_and_success_clears_it(self):
        self.refuse()
        self.onboard()
        self.stripe.account_error = None
        self.assertEqual(self.onboard().status_code, 200)
        self.assertNotEqual(self.status()['onboarding_status'], 'unavailable')
        self.assertEqual(OrganizationPaymentSettings.objects.exclude(stripe_onboarding_blocked='').count(), 0)

    def test_owner_can_try_again_after_the_wait(self):
        self.refuse()
        self.onboard()
        OrganizationPaymentSettings.objects.filter(organization=self.org).update(
            stripe_onboarding_blocked_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(self.status()['onboarding_status'], 'not_started')


class ConnectCheckTests(StripeMixin, TestCase):
    def run_check(self, key='sk_test_unit'):
        out = io.StringIO()
        with patch.dict('os.environ', {'STRIPE_SECRET_KEY': key}):
            call_command('stripe_connect_check', stdout=out)
        return out.getvalue()

    def test_refuses_non_test_keys(self):
        for key in ('sk_live_x', 'rk_live_x', '', 'sk_ci'):
            with self.assertRaises(CommandError):
                self.run_check(key)
        self.assertEqual(self.stripe.count('create_connected_account'), 0)

    def test_creates_and_closes_labelled_accounts(self):
        out = self.run_check()
        created = [kw for n, kw in self.stripe.calls if n == 'create_connected_account']
        self.assertEqual([c['country'] for c in created], ['US', 'CA'])
        self.assertTrue(all(c['metadata'] == {'purpose': 'stripe_connect_check'} for c in created))
        self.assertEqual(len(self.stripe.closed_accounts), 2)
        self.assertIn('US: OK', out)
        self.assertIn('CA: OK', out)
        self.assertNotIn('sk_test_unit', out)

    def test_reports_refusal_with_code_and_request_id(self):
        import stripe

        self.stripe.account_error = stripe.InvalidRequestError('platform as the losses collector', None, code=REFUSED,
                                                               http_status=400, headers={'request-id': 'req_unit_9'})
        out = self.run_check()
        self.assertIn(f'US: REFUSED code={REFUSED} request_id=req_unit_9', out)
        self.assertIn('CA: REFUSED', out)
        self.assertEqual(self.stripe.closed_accounts, [])


class AdminRefundsApiTests(Base):
    def failed_refund(self):
        _, payment = self.paid_trip()
        return Refund.objects.create(payment=payment, amount=D('100.00'), currency='USD', reason='cancellation',
                                     status=Refund.Status.FAILED, idempotency_key=f'unit-{payment.id}',
                                     last_error='card_declined')

    def test_list_failed_and_count_unresolved(self):
        refund = self.failed_refund()
        self.client.force_authenticate(self.admin)
        res = self.client.get('/api/refunds/', {'status': 'failed'})
        self.assertEqual(res.status_code, 200)
        rows = res.data['results'] if isinstance(res.data, dict) else res.data
        self.assertEqual([r['id'] for r in rows], [refund.id])
        self.assertEqual(self.client.get('/api/refunds/unresolved_count/').data, {'count': 1})

    def test_count_is_admin_only(self):
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.get('/api/refunds/unresolved_count/').status_code, 403)

    def test_note_is_required_for_retry_and_link(self):
        refund = self.failed_refund()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(f'/api/refunds/{refund.id}/retry/', {}, format='json').status_code, 400)
        self.assertEqual(self.client.post(f'/api/refunds/{refund.id}/link/', {'stripe_refund_id': 're_1', 'note': ' '},
                                          format='json').status_code, 400)
        self.assertEqual(self.stripe.count('refund_payment'), 0)


class ReviewFindingV2Tests(OwnerMixin, APITestCase):
    def test_other_manager_retrying_after_lost_response_never_creates_a_second_account(self):
        from organizations.models import OrganizationMember

        self.stripe.account_lost_response = True
        self.onboard()
        manager = make_user(country='CA')
        OrganizationMember.objects.create(user=manager, organization=self.org, role=OrganizationMember.Role.MANAGER)
        self.client.force_authenticate(manager)
        self.assertEqual(self.onboard().status_code, 200)
        self.onboard()
        self.assertEqual(len(self.stripe.accounts), 1)
        emails = {kw['email'] for n, kw in self.stripe.calls if n == 'create_connected_account'}
        self.assertEqual(emails, {self.owner.email})  # same parameters for the same key

    def test_idempotency_error_never_bumps_the_key(self):
        import stripe

        self.stripe.account_error = stripe.IdempotencyError('Keys for idempotent requests can only be used with the '
                                                             'same parameters', http_status=400)
        self.onboard()
        self.assertEqual(self.settings_obj().stripe_account_key_version, 0)

    def test_refusal_code_read_from_error_body_when_status_is_not_400(self):
        import stripe

        err = stripe.PermissionError('platform as the losses collector', http_status=403,
                                     json_body={'error': {'code': REFUSED, 'message': 'x'}},
                                     headers={'request-id': 'req_unit_403'})
        self.stripe.account_error = err
        res = self.onboard()
        self.assertEqual(res.status_code, 503)

    def test_alert_failure_still_shows_unavailable_not_500(self):
        import stripe

        self.stripe.account_error = stripe.InvalidRequestError('x', None, code=REFUSED, http_status=400)
        with patch('payments.services.alert_admins', side_effect=RuntimeError('mail down')):
            res = self.onboard()
        self.assertEqual(res.status_code, 503)
        self.assertEqual(self.status()['onboarding_status'], 'unavailable')

    def test_deleted_account_event_is_processed_not_retried_forever(self):
        import stripe

        self.onboard()
        account_id = self.settings_obj().stripe_account_id
        self.stripe.retrieve_account_error = stripe.InvalidRequestError('No such account', None, http_status=404)
        outcome, _ = process_stripe_event({'id': 'evt_gone', 'type': 'account.updated',
                                           'data': {'object': {'id': account_id}}})
        self.assertEqual(outcome, 'processed')
        self.assertFalse(self.settings_obj().payouts_ready)
