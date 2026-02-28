import os
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from assets.models import Package, Vehicle
from bookings.models import Booking
from organizations.models import Organization, OrganizationMember
from payments.models import OrganizationPaymentSettings, Payment, PaymentWebhookEvent
from payments.tasks import _update_payout_state


class PaymentsFlowTests(APITestCase):
    def setUp(self):
        self._old_stripe_key = os.environ.get("STRIPE_SECRET_KEY")
        self._old_stripe_webhook_secret = os.environ.get("STRIPE_WEBHOOK_SECRET")
        self._old_razorpay_webhook_secret = os.environ.get("RAZORPAY_WEBHOOK_SECRET")
        os.environ["STRIPE_SECRET_KEY"] = "sk_test_local"
        os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_local"
        os.environ["RAZORPAY_WEBHOOK_SECRET"] = "rzp_webhook_test_local"

        self.admin = User.objects.create_user(
            email="admin@test.com",
            password="Pass@123",
            role=User.Role.ADMIN,
            country=User.Country.US,
            is_staff=True,
        )
        self.customer = User.objects.create_user(
            email="customer@test.com",
            password="Pass@123",
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )
        self.host_owner = User.objects.create_user(
            email="host@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.US,
        )
        self.host_staff = User.objects.create_user(
            email="hoststaff@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.US,
        )
        self.other_customer = User.objects.create_user(
            email="other@test.com",
            password="Pass@123",
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )

        self.organization = Organization.objects.create(
            name="Org A",
            owner=self.host_owner,
            is_verified=True,
        )
        OrganizationMember.objects.create(
            user=self.host_staff,
            organization=self.organization,
            role=OrganizationMember.Role.STAFF,
        )
        OrganizationPaymentSettings.objects.create(
            organization=self.organization,
            stripe_account_id="acct_test_123",
            preferred_currency="USD",
        )

        self.package = Package.objects.create(
            name="Basic Ride",
            duration_minutes=60,
            base_price=Decimal("100.00"),
        )
        self.vehicle = Vehicle.objects.create(
            name="Tesla",
            organization=self.organization,
            category="SUV",
            registration_number="ABC-123",
            capacity=4,
        )
        self.booking = Booking.objects.create(
            user=self.customer,
            package=self.package,
            vehicle=self.vehicle,
            start_at=timezone.now(),
            end_at=timezone.now() + timedelta(hours=1),
            total_amount=Decimal("100.00"),
        )
        self.other_booking = Booking.objects.create(
            user=self.other_customer,
            package=self.package,
            vehicle=self.vehicle,
            start_at=timezone.now(),
            end_at=timezone.now() + timedelta(hours=2),
            total_amount=Decimal("120.00"),
        )

    def tearDown(self):
        if self._old_stripe_key is None:
            os.environ.pop("STRIPE_SECRET_KEY", None)
        else:
            os.environ["STRIPE_SECRET_KEY"] = self._old_stripe_key

        if self._old_stripe_webhook_secret is None:
            os.environ.pop("STRIPE_WEBHOOK_SECRET", None)
        else:
            os.environ["STRIPE_WEBHOOK_SECRET"] = self._old_stripe_webhook_secret

        if self._old_razorpay_webhook_secret is None:
            os.environ.pop("RAZORPAY_WEBHOOK_SECRET", None)
        else:
            os.environ["RAZORPAY_WEBHOOK_SECRET"] = self._old_razorpay_webhook_secret

    def _auth_as(self, email: str, password: str = "Pass@123"):
        token_url = reverse("token_obtain_pair")
        response = self.client.post(token_url, {"email": email, "password": password}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")

    @patch("payments.tasks.process_host_payout.delay")
    @patch("payments.services._get_gateway_adapter")
    def test_create_payment_uses_idempotency_key(self, mock_adapter_factory, mock_payout_delay):
        adapter = mock_adapter_factory.return_value
        adapter.charge_customer.return_value = {"id": "pi_test_1", "status": "succeeded"}
        adapter.transfer_to_host.return_value = {"id": "tr_test_1", "status": "succeeded"}

        self._auth_as("customer@test.com")
        url = reverse("payment-list")
        headers = {"HTTP_IDEMPOTENCY_KEY": "idem-1"}

        first = self.client.post(url, {"booking_id": self.booking.id}, format="json", **headers)
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)

        second = self.client.post(url, {"booking_id": self.booking.id}, format="json", **headers)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data["id"], second.data["id"])
        self.assertEqual(Payment.objects.filter(idempotency_key="idem-1").count(), 1)

        payment = Payment.objects.get(id=first.data["id"])
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)
        mock_payout_delay.assert_called()

    @patch("payments.tasks.process_host_payout.delay")
    @patch("payments.services._get_gateway_adapter")
    def test_idempotency_key_cannot_be_reused_for_different_booking(
        self, mock_adapter_factory, mock_payout_delay
    ):
        adapter = mock_adapter_factory.return_value
        adapter.charge_customer.return_value = {"id": "pi_test_idem_conflict", "status": "succeeded"}
        adapter.transfer_to_host.return_value = {"id": "tr_test_idem_conflict", "status": "succeeded"}

        second_booking_same_customer = Booking.objects.create(
            user=self.customer,
            package=self.package,
            vehicle=self.vehicle,
            start_at=timezone.now() + timedelta(hours=3),
            end_at=timezone.now() + timedelta(hours=4),
            total_amount=Decimal("140.00"),
        )

        self._auth_as("customer@test.com")
        url = reverse("payment-list")
        headers = {"HTTP_IDEMPOTENCY_KEY": "idem-conflict-1"}

        first = self.client.post(url, {"booking_id": self.booking.id}, format="json", **headers)
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)

        second = self.client.post(
            url, {"booking_id": second_booking_same_customer.id}, format="json", **headers
        )
        self.assertEqual(second.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("different booking", str(second.data))
        self.assertEqual(Payment.objects.filter(idempotency_key="idem-conflict-1").count(), 1)

    @patch("payments.services._get_gateway_adapter")
    def test_customer_cannot_pay_other_customers_booking(self, mock_adapter_factory):
        adapter = mock_adapter_factory.return_value
        adapter.charge_customer.return_value = {"id": "pi_test_2", "status": "succeeded"}

        self._auth_as("customer@test.com")
        url = reverse("payment-list")
        response = self.client.post(url, {"booking_id": self.other_booking.id}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    @patch("payments.services._get_gateway_adapter")
    def test_create_payment_rejected_when_pending_payment_exists(self, mock_adapter_factory):
        """Without idempotency key, a second payment attempt is rejected when a PENDING payment exists."""
        Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_pending_1",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )

        self._auth_as("customer@test.com")
        url = reverse("payment-list")
        response = self.client.post(url, {"booking_id": self.booking.id}, format="json")

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("payment in progress", str(response.data).lower())
        mock_adapter_factory.return_value.charge_customer.assert_not_called()
        self.assertEqual(Payment.objects.filter(booking=self.booking).count(), 1)

    @patch("payments.services._get_gateway_adapter")
    def test_refund_cannot_exceed_remaining_amount(self, mock_adapter_factory):
        adapter = mock_adapter_factory.return_value
        adapter.refund_payment.return_value = {"id": "re_test_1", "status": "succeeded"}

        payment = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_refund_1",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )

        self._auth_as("customer@test.com")
        refund_url = reverse("payment-refund", kwargs={"pk": payment.id})
        response = self.client.post(refund_url, {"amount": "150.00"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @patch("payments.services._get_gateway_adapter")
    def test_role_based_payment_listing(self, mock_adapter_factory):
        payment_customer = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_scope_1",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )
        Payment.objects.create(
            customer=self.other_customer,
            organization=self.organization,
            booking=self.other_booking,
            amount=Decimal("120.00"),
            currency="USD",
            status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_scope_2",
            host_payout_amount=Decimal("102.00"),
            commission_amount=Decimal("18.00"),
        )

        list_url = reverse("payment-list")

        self._auth_as("customer@test.com")
        customer_res = self.client.get(list_url)
        self.assertEqual(customer_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(customer_res.data), 1)
        self.assertEqual(customer_res.data[0]["id"], payment_customer.id)

        self._auth_as("hoststaff@test.com")
        host_res = self.client.get(list_url)
        self.assertEqual(host_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(host_res.data), 2)

        self._auth_as("admin@test.com")
        admin_res = self.client.get(list_url)
        self.assertEqual(admin_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(admin_res.data), 2)

    @patch("stripe.Webhook.construct_event")
    @patch("payments.services._get_gateway_adapter")
    def test_stripe_webhook_deduplicates_event(self, mock_adapter_factory, mock_construct_event):
        adapter = mock_adapter_factory.return_value
        adapter.transfer_to_host.return_value = {"id": "tr_webhook_1", "status": "succeeded"}

        payment = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_webhook_1",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )

        mock_construct_event.return_value = {
            "id": "evt_123",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_webhook_1"}},
        }

        webhook_url = reverse("stripe_webhook")
        payload = {"any": "payload"}
        headers = {"HTTP_STRIPE_SIGNATURE": "sig_test"}

        first = self.client.post(webhook_url, payload, format="json", **headers)
        second = self.client.post(webhook_url, payload, format="json", **headers)

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(second.data["detail"], "duplicate_ignored")
        self.assertEqual(PaymentWebhookEvent.objects.filter(provider="stripe", event_id="evt_123").count(), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)

    @patch("payments.tasks.process_host_payout.delay")
    @patch("stripe.Webhook.construct_event")
    def test_stripe_webhook_accepts_valid_signature_vector(self, mock_construct_event, mock_payout_delay):
        payment = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_sig_123",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )

        payload = {
            "id": "evt_sig_1",
            "type": "payment_intent.succeeded",
            "data": {"object": {"id": "pi_sig_123"}},
        }
        mock_construct_event.return_value = payload

        response = self.client.generic(
            "POST",
            reverse("stripe_webhook"),
            data=json.dumps(payload).encode("utf-8"),
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig_valid_mock",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(
            PaymentWebhookEvent.objects.filter(provider="stripe", event_id="evt_sig_1").count(),
            1,
        )
        mock_payout_delay.assert_called_once()

    @patch("payments.tasks.process_host_payout.delay")
    def test_razorpay_webhook_accepts_valid_signature_vector(self, mock_payout_delay):
        payment = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.PENDING,
            gateway=Payment.Gateway.RAZORPAY,
            transaction_id="pay_sig_123",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
        )

        payload = {
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": "pay_sig_123"}}},
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            os.environ["RAZORPAY_WEBHOOK_SECRET"].encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()

        response = self.client.generic(
            "POST",
            reverse("razorpay_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature,
            HTTP_X_RAZORPAY_EVENT_ID="rzp_evt_sig_1",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(
            PaymentWebhookEvent.objects.filter(provider="razorpay", event_id="rzp_evt_sig_1").count(),
            1,
        )
        mock_payout_delay.assert_called_once()

    def test_razorpay_webhook_rejects_invalid_signature(self):
        webhook_url = reverse("razorpay_webhook")
        payload = {"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_123"}}}}
        response = self.client.post(
            webhook_url,
            payload,
            format="json",
            HTTP_X_RAZORPAY_SIGNATURE="invalid",
        )
        self.assertIn(
            response.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
            "Invalid webhook signature must not return 400.",
        )

    def test_razorpay_webhook_requires_event_id_header(self):
        """Missing X-Razorpay-Event-Id header returns 400 to avoid attacker-controlled event_id for dedup."""
        payload = {"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_123"}}}}
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            os.environ["RAZORPAY_WEBHOOK_SECRET"].encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
        response = self.client.generic(
            "POST",
            reverse("razorpay_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=signature,
            # No HTTP_X_RAZORPAY_EVENT_ID
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("X-Razorpay-Event-Id", response.data.get("detail", ""))

    def test_update_payout_state_refreshes_updated_at_for_queryset_update(self):
        payment = Payment.objects.create(
            customer=self.customer,
            organization=self.organization,
            booking=self.booking,
            amount=Decimal("100.00"),
            currency="USD",
            status=Payment.Status.SUCCEEDED,
            gateway=Payment.Gateway.STRIPE,
            transaction_id="pi_update_payout_state_ts",
            host_payout_amount=Decimal("85.00"),
            commission_amount=Decimal("15.00"),
            payout_status=Payment.PayoutStatus.PROCESSING,
        )

        original_updated_at = payment.updated_at
        _update_payout_state(
            payment.id,
            payout_status=Payment.PayoutStatus.PAID,
            payout_reference="tr_update_ts_1",
            payout_last_error="",
        )
        payment.refresh_from_db()

        self.assertEqual(payment.payout_status, Payment.PayoutStatus.PAID)
        self.assertEqual(payment.payout_reference, "tr_update_ts_1")
        self.assertGreater(payment.updated_at, original_updated_at)
