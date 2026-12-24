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

    def test_retrieve_account_returns_plain_data(self):
        account = obj(stripe.Account, {'id': 'acct_1', 'object': 'account', 'charges_enabled': True,
                                       'payouts_enabled': True, 'details_submitted': True,
                                       'capabilities': {'transfers': 'active', 'card_payments': 'active'}})
        with patch('stripe.Account.retrieve', return_value=account):
            data = self.gw.retrieve_account('acct_1')
        self.assertEqual(type(data), dict)
        self.assertEqual(type(data['capabilities']), dict)
        self.assertEqual(data['capabilities'].get('transfers'), 'active')
        self.assertTrue(data['payouts_enabled'])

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
    def test_onboard_handles_real_account_objects(self):
        from payments.management.commands.stripe_test_run import Command
        from vrcrides.testing import make_org, make_user

        org = make_org(make_user(country='CA'), payouts=False, country='CA')
        data = {'id': 'acct_run', 'object': 'account', 'charges_enabled': True, 'payouts_enabled': True,
                'details_submitted': True, 'capabilities': {'transfers': 'active', 'card_payments': 'active'}}
        cmd = Command()
        cmd.stripe, cmd.run_id = stripe, 'unit'
        with patch('stripe.Account.create', return_value=obj(stripe.Account, data)), \
                patch('stripe.Account.retrieve', return_value=obj(stripe.Account, data)):
            settings_obj = cmd._onboard('CA', org)
        self.assertTrue(settings_obj.payouts_ready)
        self.assertEqual(settings_obj.stripe_account_id, 'acct_run')
