"""The real StripeGateway against real stripe-python objects (construct_from), not FakeStripe.

stripe-python 13+ objects are not dicts: .get() and dict() raise. Every response must be
turned into plain data at the gateway boundary.
"""
from decimal import Decimal as D
from unittest.mock import patch

import stripe
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.gateways.stripe import StripeGateway

KEY = 'sk_test_unit'


def obj(cls, data):
    return cls.construct_from(data, KEY)


def page(cls_data, url='/v1/x'):
    return stripe.ListObject.construct_from({'object': 'list', 'data': cls_data, 'has_more': False, 'url': url}, KEY)


@patch.dict('os.environ', {'STRIPE_SECRET_KEY': KEY})
class StripeGatewayObjectTests(TestCase):
    def setUp(self):
        self.gw = StripeGateway()

    def test_list_transfers_returns_plain_metadata(self):
        transfers = page([{'id': 'tr_1', 'object': 'transfer', 'amount': 34000, 'currency': 'usd', 'amount_reversed': 500,
                           'transfer_group': 'booking-9', 'metadata': {'payment_id': '7'}}], '/v1/transfers')
        with patch('stripe.Transfer.list', return_value=transfers):
            found = self.gw.list_transfers(transfer_group='booking-9')
        self.assertEqual(found, [{'id': 'tr_1', 'amount': D('340.00'), 'currency': 'USD', 'amount_reversed': D('5.00'),
                                  'metadata': {'payment_id': '7'}, 'transfer_group': 'booking-9'}])
        self.assertEqual(type(found[0]['metadata']), dict)

    def test_charge_settlement_reads_expanded_objects(self):
        intent = obj(stripe.PaymentIntent, {
            'id': 'pi_1', 'object': 'payment_intent', 'payment_method': {'id': 'pm_1', 'object': 'payment_method'},
            'latest_charge': {'id': 'ch_1', 'object': 'charge', 'balance_transaction': {
                'id': 'txn_1', 'object': 'balance_transaction', 'currency': 'usd', 'amount': 21900,
                'exchange_rate': 0.73}},
        })
        with patch('stripe.PaymentIntent.retrieve', return_value=intent):
            data = self.gw.get_charge_settlement('pi_1')
        self.assertEqual((data['charge_id'], data['payment_method_id'], data['settlement_currency']),
                         ('ch_1', 'pm_1', 'USD'))
        self.assertEqual((data['settlement_amount'], data['exchange_rate']), (D('219.00'), D('0.73')))

    def test_money_calls_return_plain_dicts(self):
        with patch('stripe.Refund.create', return_value=obj(stripe.Refund, {'id': 're_1', 'object': 'refund',
                                                                             'status': 'succeeded'})):
            self.assertEqual(self.gw.refund_payment('pi_1', D('10'), idempotency_key='k'),
                             {'id': 're_1', 'status': 'succeeded'})
        with patch('stripe.Transfer.create_reversal',
                   return_value=obj(stripe.StripeObject, {'id': 'trr_1', 'object': 'transfer_reversal'})):
            self.assertEqual(self.gw.reverse_transfer('tr_1', D('5'), idempotency_key='k')['id'], 'trr_1')
        with patch('stripe.PaymentIntent.create', return_value=obj(stripe.PaymentIntent, {
                'id': 'pi_2', 'object': 'payment_intent', 'status': 'requires_payment_method', 'client_secret': 's',
                'amount': 100, 'currency': 'cad'})):
            intent = self.gw.charge_customer(D('1'), 'CAD', {}, idempotency_key='k')
        self.assertEqual((intent['id'], intent['status']), ('pi_2', 'requires_payment_method'))

    def test_list_refunds_and_reversals_return_plain_data(self):
        refunds = page([{'id': 're_1', 'object': 'refund', 'amount': 1000, 'currency': 'usd', 'status': 'succeeded',
                         'payment_intent': 'pi_1', 'metadata': {'refund_id': '3'}}], '/v1/refunds')
        with patch('stripe.Refund.list', return_value=refunds):
            found = self.gw.list_refunds(payment_intent='pi_1')
        self.assertEqual(found[0]['metadata'], {'refund_id': '3'})
        self.assertEqual((found[0]['amount'], found[0]['currency']), (D('10.00'), 'USD'))
        reversals = page([{'id': 'trr_1', 'object': 'transfer_reversal', 'amount': 500, 'currency': 'usd',
                           'metadata': {'vrc_tag': 'refund-3'}}], '/v1/transfers/tr_1/reversals')
        with patch('stripe.Transfer.list_reversals', return_value=reversals):
            found = self.gw.list_transfer_reversals('tr_1')
        self.assertEqual(found, [{'id': 'trr_1', 'amount': D('5.00'), 'metadata': {'vrc_tag': 'refund-3'}}])


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
@patch.dict('os.environ', {'STRIPE_SECRET_KEY': KEY, 'STRIPE_WEBHOOK_SECRET': 'whsec_unit'})
class StripeWebhookObjectTests(TestCase):
    def test_webhook_accepts_a_real_event_object(self):
        from payments.models import PaymentWebhookEvent

        event = obj(stripe.Event, {'id': 'evt_1', 'object': 'event', 'type': 'account.updated',
                                   'data': {'object': {'id': 'acct_none', 'object': 'account',
                                                       'capabilities': {'transfers': 'active'}}}})
        with patch('stripe.Webhook.construct_event', return_value=event):
            res = self.client.post(reverse('stripe_webhook'), data=b'{}', content_type='application/json',
                                   HTTP_STRIPE_SIGNATURE='sig')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(PaymentWebhookEvent.objects.filter(event_id='evt_1').exists())


@patch.dict('os.environ', {'STRIPE_SECRET_KEY': KEY})
class StripeTestRunOnboardTests(TestCase):
    def test_every_journey_step_exists(self):
        from payments.management.commands.stripe_test_run import Command

        for name in ('_onboard', '_book', '_pay', '_confirm', '_lost_transfer_retry', '_renter_side', '_journey'):
            self.assertTrue(callable(getattr(Command, name, None)), name)

    def test_onboard_uses_the_apps_v2_onboarding_and_reads_readiness(self):
        from stripe.v2.core import AccountLink

        from payments.management.commands.stripe_test_run import Command
        from vrcrides.testing import make_org, make_user

        org = make_org(make_user(country='CA'), payouts=False, country='CA')
        cmd = Command()
        cmd.stripe, cmd.run_id, cmd.onboard_wait = stripe, 'unit', 0
        link = AccountLink.construct_from({'object': 'v2.core.account_link', 'url': 'https://connect.stripe.com/x'}, KEY)
        with patch(f'{ACCOUNT_SVC}.create', return_value=v2_account('pending', None)) as create, \
                patch(f'{LINK_SVC}.create', return_value=link), \
                patch(f'{ACCOUNT_SVC}.retrieve', return_value=v2_account()):
            settings_obj = cmd._onboard('CA', org)
        self.assertEqual(create.call_args.args[0]['identity'], {'country': 'CA'})
        self.assertTrue(settings_obj.payouts_ready)
        self.assertEqual(settings_obj.stripe_account_id, 'acct_v2')


ACCOUNT_SVC = 'stripe.v2.core._account_service.AccountService'
LINK_SVC = 'stripe.v2.core._account_link_service.AccountLinkService'
EVENT_SVC = 'stripe.v2.core._event_service.EventService'


def v2_account(transfers='active', payouts='active', entries=(), summary=None, include_requirements=True):
    from stripe.v2.core import Account

    stripe_balance = {}
    if transfers is not None:
        stripe_balance['stripe_transfers'] = {'status': transfers, 'status_details': []}
    if payouts is not None:
        stripe_balance['payouts'] = {'status': payouts, 'status_details': []}
    data = {'id': 'acct_v2', 'object': 'v2.core.account', 'dashboard': 'express',
            'configuration': {'recipient': {'capabilities': {'stripe_balance': stripe_balance}}}}
    if include_requirements:
        data['requirements'] = {'entries': list(entries), 'summary': summary}
    return Account.construct_from(data, KEY)


@patch.dict('os.environ', {'STRIPE_SECRET_KEY': KEY})
class StripeAccountsV2GatewayTests(TestCase):
    """Owner accounts are Accounts v2 (POST /v2/core/accounts) with v2 account links."""

    def setUp(self):
        self.gw = StripeGateway()

    def test_create_owner_account_uses_v2_recipient_body(self):
        with patch(f'{ACCOUNT_SVC}.create', return_value=v2_account('pending', None)) as create:
            data = self.gw.create_connected_account(country='CA', email='owner@test.com', organization_id=7,
                                                    idempotency_key='connect-account-7-CA')
        self.assertEqual(data['id'], 'acct_v2')
        params, options = create.call_args.args
        self.assertEqual(options, {'idempotency_key': 'connect-account-7-CA'})
        self.assertEqual(params['dashboard'], 'express')
        self.assertEqual(params['defaults']['responsibilities'],
                         {'fees_collector': 'application', 'losses_collector': 'application'})
        self.assertEqual(params['configuration'],
                         {'recipient': {'capabilities': {'stripe_balance': {'stripe_transfers': {'requested': True}}}}})
        self.assertEqual(params['contact_email'], 'owner@test.com')
        self.assertEqual(params['identity'], {'country': 'CA'})
        self.assertEqual(params['metadata'], {'organization_id': '7'})
        self.assertIn('configuration.recipient', params['include'])
        self.assertIn('requirements', params['include'])
        self.assertNotIn('tos_acceptance', str(params))  # no recipient service agreement

    def test_account_link_is_v2_recipient_onboarding(self):
        from stripe.v2.core import AccountLink

        link = AccountLink.construct_from({'object': 'v2.core.account_link', 'account': 'acct_v2',
                                           'url': 'https://connect.stripe.com/setup/x', 'expires_at': '2026-12-24T10:00:00Z'},
                                          KEY)
        with patch(f'{LINK_SVC}.create', return_value=link) as create:
            data = self.gw.create_account_link(account_id='acct_v2', refresh_url='https://app/r', return_url='https://app/b')
        self.assertEqual(data['url'], 'https://connect.stripe.com/setup/x')
        params = create.call_args.args[0]
        self.assertEqual(params, {'account': 'acct_v2', 'use_case': {'type': 'account_onboarding', 'account_onboarding': {
            'configurations': ['recipient'], 'refresh_url': 'https://app/r', 'return_url': 'https://app/b'}}})

    def test_account_link_for_submitted_owner_is_account_update(self):
        from stripe.v2.core import AccountLink

        link = AccountLink.construct_from({'object': 'v2.core.account_link', 'url': 'https://u'}, KEY)
        with patch(f'{LINK_SVC}.create', return_value=link) as create:
            self.gw.create_account_link(account_id='acct_v2', refresh_url='https://app/r', return_url='https://app/b',
                                        use_case='account_update')
        params = create.call_args.args[0]
        self.assertEqual(params['use_case']['type'], 'account_update')
        self.assertEqual(params['use_case']['account_update']['configurations'], ['recipient'])

    def test_retrieve_account_reads_v2_readiness(self):
        with patch(f'{ACCOUNT_SVC}.retrieve', return_value=v2_account()) as retrieve:
            data = self.gw.retrieve_account('acct_v2')
        self.assertEqual(retrieve.call_args.args[0], 'acct_v2')
        self.assertIn('configuration.recipient', retrieve.call_args.args[1]['include'])
        self.assertEqual(data, {'id': 'acct_v2', 'transfers': 'active', 'payouts': 'active',
                                'requirements_status': 'none', 'requirements_due': [], 'requirements_errors': False})

    def test_retrieve_account_lists_what_the_owner_must_do(self):
        entries = [
            {'description': 'Bank account', 'awaiting_action_from': 'user', 'errors': [],
             'minimum_deadline': {'status': 'past_due'}},
            {'description': 'ID document', 'awaiting_action_from': 'user',
             'errors': [{'code': 'verification_document_expired', 'description': 'Expired'}],
             'minimum_deadline': {'status': 'currently_due'}},
            {'description': 'Stripe review', 'awaiting_action_from': 'stripe', 'errors': [],
             'minimum_deadline': {'status': 'currently_due'}},
            {'description': 'Later thing', 'awaiting_action_from': 'user', 'errors': [],
             'minimum_deadline': {'status': 'eventually_due'}},
        ]
        acct = v2_account('restricted', 'restricted', entries, {'minimum_deadline': {'status': 'past_due'}})
        with patch(f'{ACCOUNT_SVC}.retrieve', return_value=acct):
            data = self.gw.retrieve_account('acct_v2')
        self.assertEqual(data['requirements_status'], 'past_due')
        self.assertEqual(data['requirements_due'], ['Bank account', 'ID document'])
        self.assertTrue(data['requirements_errors'])

    def test_missing_fields_are_unknown_not_ready(self):
        with patch(f'{ACCOUNT_SVC}.retrieve', return_value=v2_account(None, None, include_requirements=False)):
            data = self.gw.retrieve_account('acct_v2')
        self.assertIsNone(data['transfers'])
        self.assertIsNone(data['payouts'])
        self.assertIsNone(data['requirements_status'])

    def test_close_account(self):
        with patch(f'{ACCOUNT_SVC}.close', return_value=v2_account()) as close:
            self.gw.close_account('acct_v2')
        self.assertEqual(close.call_args.args[0], 'acct_v2')

    def test_account_link_returned_event_gives_account_id(self):
        from stripe.v2.core import Event

        event = Event.construct_from({'id': 'evt_1', 'object': 'v2.core.event', 'type': 'v2.core.account_link.returned',
                                      'data': {'account_id': 'acct_v2', 'configurations': ['recipient'],
                                               'use_case': 'account_onboarding'}}, KEY)
        with patch(f'{EVENT_SVC}.retrieve', return_value=event):
            self.assertEqual(self.gw.retrieve_event_account_id('evt_1'), 'acct_v2')
