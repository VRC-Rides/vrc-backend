"""
Payment API tests (ported to the one-account marketplace model).

Changes from the pre-marketplace versions are noted per test. Fixtures now use
an approved owner with payouts enabled and a car with a daily rate and photo,
because the listing gate and payout checks require them.
"""

import hashlib
import hmac
import json
import os
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIRequestFactory, APITestCase

from bookings.models import Booking
from bookings.services import create_booking
from organizations.models import OrganizationMember
from payments.models import Payment, PaymentWebhookEvent
from payments.tasks import _update_payout_state
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car


class PaymentsFlowTests(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('admin@test.com', admin=True)
        self.customer = make_user('customer@test.com')
        self.other_customer = make_user('other@test.com')
        self.host_owner, self.organization, self.vehicle = owner_with_car(daily_rate='100.00')
        self.host_staff = make_user('hoststaff@test.com')
        OrganizationMember.objects.create(user=self.host_staff, organization=self.organization,
                                          role=OrganizationMember.Role.STAFF)
        start = days_from_now(3)
        self.booking = create_booking(user=self.customer, vehicle=self.vehicle, start_at=start,
                                      end_at=start + timedelta(days=1))
        self.other_booking = create_booking(user=self.other_customer, vehicle=self.vehicle,
                                            start_at=start + timedelta(days=2), end_at=start + timedelta(days=4))

    def _auth_as(self, user):
        self.client.force_authenticate(user)

    def test_create_payment_uses_idempotency_key(self):
        # Changed: payout is no longer queued at booking time (brief item 11); the
        # booking is confirmed by the successful charge and the owner is paid 24h
        # after the trip completes.
        self._auth_as(self.customer)
        url = reverse('payment-list')
        first = self.client.post(url, {'booking_id': self.booking.id}, format='json', HTTP_IDEMPOTENCY_KEY='idem-1')
        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        self.stripe.set_status(first.data['transaction_id'], 'succeeded')
        second = self.client.post(url, {'booking_id': self.booking.id}, format='json', HTTP_IDEMPOTENCY_KEY='idem-1')
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertEqual(Payment.objects.filter(idempotency_key='idem-1').count(), 1)

        payment = Payment.objects.get(id=first.data['id'])
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)
        self.assertEqual(self.stripe.count('transfer_to_host'), 0)
        self.assertEqual(self.stripe.count('charge_customer'), 1)

    def test_idempotency_key_cannot_be_reused_for_different_booking(self):
        start = days_from_now(30)
        second_booking_same_customer = create_booking(
            user=self.customer, vehicle=self.vehicle, start_at=start, end_at=start + timedelta(days=1)
        )
        self._auth_as(self.customer)
        url = reverse('payment-list')
        first = self.client.post(url, {'booking_id': self.booking.id}, format='json',
                                 HTTP_IDEMPOTENCY_KEY='idem-conflict-1')
        self.assertEqual(first.status_code, status.HTTP_201_CREATED, first.data)
        second = self.client.post(url, {'booking_id': second_booking_same_customer.id}, format='json',
                                  HTTP_IDEMPOTENCY_KEY='idem-conflict-1')
        self.assertEqual(second.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('different booking', str(second.data))
        self.assertEqual(Payment.objects.filter(idempotency_key='idem-conflict-1').count(), 1)

    def test_customer_cannot_pay_other_customers_booking(self):
        self._auth_as(self.customer)
        response = self.client.post(reverse('payment-list'), {'booking_id': self.other_booking.id}, format='json')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_create_payment_rejected_when_pending_payment_exists(self):
        # Changed (brief item 7): a second attempt while a payment is pending now
        # resumes the existing PaymentIntent instead of failing with 400. The
        # invariant this test protects is unchanged: never a second charge.
        self._auth_as(self.customer)
        url = reverse('payment-list')
        first = self.client.post(url, {'booking_id': self.booking.id}, format='json')
        second = self.client.post(url, {'booking_id': self.booking.id}, format='json')
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['id'], second.data['id'])
        self.assertEqual(self.stripe.count('charge_customer'), 1)
        self.assertEqual(Payment.objects.filter(booking=self.booking).count(), 1)

    def test_refund_cannot_exceed_remaining_amount(self):
        # Changed (brief item 1): direct refunds are admin-only, so the admin calls it.
        payment = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=Decimal('100.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_refund_1',
            host_payout_amount=Decimal('85.00'), commission_amount=Decimal('15.00'),
        )
        self._auth_as(self.admin)
        response = self.client.post(reverse('payment-refund', kwargs={'pk': payment.id}), {'amount': '150.00'},
                                    format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_role_based_payment_listing(self):
        # Changed: no customer/host roles. Renters see their own payments; members
        # of the owning organization see their cars' payments; admins see all.
        payment_customer = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=Decimal('100.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_scope_1',
        )
        Payment.objects.create(
            customer=self.other_customer, organization=self.organization, booking=self.other_booking,
            amount=Decimal('120.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_scope_2',
        )
        url = reverse('payment-list')
        self._auth_as(self.customer)
        res = self.client.get(url)
        self.assertEqual([p['id'] for p in res.data], [payment_customer.id])
        self._auth_as(self.host_staff)
        self.assertEqual(len(self.client.get(url).data), 2)
        self._auth_as(self.admin)
        self.assertEqual(len(self.client.get(url).data), 2)
        self._auth_as(make_user())
        self.assertEqual(len(self.client.get(url).data), 0)

    def test_payment_list_filters_by_booking_within_scope(self):
        mine = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=Decimal('100.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_filter_1',
        )
        Payment.objects.create(
            customer=self.other_customer, organization=self.organization, booking=self.other_booking,
            amount=Decimal('120.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_filter_2',
        )
        url = reverse('payment-list')
        self._auth_as(self.host_staff)
        res = self.client.get(url, {'booking': self.booking.id})
        self.assertEqual([p['id'] for p in res.data], [mine.id])
        # The filter never widens scope: another renter's booking id returns nothing.
        self._auth_as(self.customer)
        self.assertEqual(self.client.get(url, {'booking': self.other_booking.id}).data, [])
        # A non-numeric value is ignored rather than raising.
        self.assertEqual(len(self.client.get(url, {'booking': 'abc'}).data), 1)

    def _pending_payment(self, intent_id):
        payment = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=self.booking.total_amount, currency='USD', status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE, transaction_id=intent_id,
            host_payout_amount=self.booking.owner_payout_amount, commission_amount=self.booking.commission_amount,
        )
        self.stripe.set_status(intent_id, 'succeeded')
        return payment

    @patch('stripe.Webhook.construct_event')
    def test_stripe_webhook_deduplicates_event(self, mock_construct_event):
        payment = self._pending_payment('pi_webhook_1')
        mock_construct_event.return_value = {
            'id': 'evt_123', 'type': 'payment_intent.succeeded', 'data': {'object': {'id': 'pi_webhook_1'}},
        }
        webhook_url = reverse('stripe_webhook')
        first = self.client.post(webhook_url, {'any': 'payload'}, format='json', HTTP_STRIPE_SIGNATURE='sig_test')
        second = self.client.post(webhook_url, {'any': 'payload'}, format='json', HTTP_STRIPE_SIGNATURE='sig_test')
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(second.data['detail'], 'duplicate_ignored')
        self.assertEqual(PaymentWebhookEvent.objects.filter(provider='stripe', event_id='evt_123').count(), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)

    @patch('stripe.Webhook.construct_event')
    def test_stripe_webhook_accepts_valid_signature_vector(self, mock_construct_event):
        # Changed (brief item 11): the webhook confirms the booking but does not pay the owner yet.
        payment = self._pending_payment('pi_sig_123')
        payload = {'id': 'evt_sig_1', 'type': 'payment_intent.succeeded', 'data': {'object': {'id': 'pi_sig_123'}}}
        mock_construct_event.return_value = payload
        response = self.client.generic('POST', reverse('stripe_webhook'), data=json.dumps(payload).encode('utf-8'),
                                       content_type='application/json', HTTP_STRIPE_SIGNATURE='sig_valid_mock')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(PaymentWebhookEvent.objects.filter(provider='stripe', event_id='evt_sig_1').count(), 1)
        self.assertEqual(self.stripe.count('transfer_to_host'), 0)

    def test_stripe_webhook_rejects_bad_signature(self):
        response = self.client.post(reverse('stripe_webhook'), {'a': 1}, format='json', HTTP_STRIPE_SIGNATURE='bad')
        self.assertIn(response.status_code, (401, 403))

    def _razorpay_request(self, body, signature, event_id='rzp_evt_sig_1'):
        from payments.views import RazorpayWebhookView

        headers = {'HTTP_X_RAZORPAY_SIGNATURE': signature}
        if event_id:
            headers['HTTP_X_RAZORPAY_EVENT_ID'] = event_id
        request = APIRequestFactory().generic('POST', '/api/webhooks/razorpay/', data=body,
                                              content_type='application/json', **headers)
        return RazorpayWebhookView.as_view()(request)

    def _rzp_signed(self, payload):
        body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
        sig = hmac.new(os.environ['RAZORPAY_WEBHOOK_SECRET'].encode('utf-8'), body, hashlib.sha256).hexdigest()
        return body, sig

    def test_razorpay_webhook_is_disabled_by_default(self):
        # New (India removed): no Razorpay route unless RAZORPAY_ENABLED=true.
        from django.urls import NoReverseMatch

        with self.assertRaises(NoReverseMatch):
            reverse('razorpay_webhook')
        body, sig = self._rzp_signed({'event': 'payment.captured', 'payload': {}})
        self.assertEqual(self._razorpay_request(body, sig).status_code, 404)

    @override_settings(RAZORPAY_ENABLED=True)
    def test_razorpay_webhook_accepts_valid_signature_vector(self):
        payment = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=self.booking.total_amount, currency='USD', status=Payment.Status.PENDING,
            gateway=Payment.Gateway.RAZORPAY, transaction_id='pay_sig_123',
        )
        body, sig = self._rzp_signed({'event': 'payment.captured',
                                      'payload': {'payment': {'entity': {'id': 'pay_sig_123'}}}})
        response = self._razorpay_request(body, sig)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(PaymentWebhookEvent.objects.filter(provider='razorpay', event_id='rzp_evt_sig_1').count(), 1)

    @override_settings(RAZORPAY_ENABLED=True)
    def test_razorpay_webhook_rejects_invalid_signature(self):
        body, _ = self._rzp_signed({'event': 'payment.captured', 'payload': {}})
        response = self._razorpay_request(body, 'invalid')
        self.assertIn(response.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))

    @override_settings(RAZORPAY_ENABLED=True)
    def test_razorpay_webhook_requires_event_id_header(self):
        body, sig = self._rzp_signed({'event': 'payment.captured', 'payload': {'payment': {'entity': {'id': 'p'}}}})
        response = self._razorpay_request(body, sig, event_id=None)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('X-Razorpay-Event-Id', response.data.get('detail', ''))

    def test_update_payout_state_refreshes_updated_at_for_queryset_update(self):
        payment = Payment.objects.create(
            customer=self.customer, organization=self.organization, booking=self.booking,
            amount=Decimal('100.00'), currency='USD', status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_update_payout_state_ts',
            payout_status=Payment.PayoutStatus.PROCESSING,
        )
        original_updated_at = payment.updated_at
        _update_payout_state(payment.id, payout_status=Payment.PayoutStatus.PAID, payout_reference='tr_update_ts_1',
                             payout_last_error='')
        payment.refresh_from_db()
        self.assertEqual(payment.payout_status, Payment.PayoutStatus.PAID)
        self.assertEqual(payment.payout_reference, 'tr_update_ts_1')
        self.assertGreater(payment.updated_at, original_updated_at)


class ConnectOnboardingTests(StripeMixin, APITestCase):
    def test_canadian_owner_gets_canadian_express_account(self):
        owner = make_user(country='CA')
        from vrcrides.access import personal_organization_for

        org = personal_organization_for(owner)
        self.assertEqual(org.country, 'CA')
        self.client.force_authenticate(owner)
        res = self.client.post(reverse('org-payouts-connect-onboarding', args=[org.id]),
                               {'return_url': 'https://app.test/r', 'refresh_url': 'https://app.test/f'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['country'], 'CA')
        call = [kw for n, kw in self.stripe.calls if n == 'create_connected_account'][0]
        self.assertEqual(call['country'], 'CA')
        org.payment_settings.refresh_from_db()
        self.assertEqual(org.payment_settings.preferred_currency, 'CAD')

    def test_other_member_cannot_onboard_someone_elses_org(self):
        owner = make_user()
        from vrcrides.access import personal_organization_for

        org = personal_organization_for(owner)
        self.client.force_authenticate(make_user())
        res = self.client.post(reverse('org-payouts-connect-onboarding', args=[org.id]),
                               {'return_url': 'https://app.test/r', 'refresh_url': 'https://app.test/f'}, format='json')
        self.assertEqual(res.status_code, 403)

