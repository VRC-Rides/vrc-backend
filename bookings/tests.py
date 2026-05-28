from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from assets.models import Package, Vehicle
from bookings.models import Booking
from organizations.models import Organization, OrganizationMember


class BookingFlowTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            email="booking-admin@test.com",
            password="Pass@123",
            role=User.Role.ADMIN,
            country=User.Country.US,
            is_staff=True,
        )
        self.customer = User.objects.create_user(
            email="booking-customer@test.com",
            password="Pass@123",
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )
        self.host = User.objects.create_user(
            email="booking-host@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.US,
        )

        self.organization = Organization.objects.create(
            name="Booking Org",
            owner=self.host,
            is_verified=True,
        )
        OrganizationMember.objects.create(
            user=self.host,
            organization=self.organization,
            role=OrganizationMember.Role.OWNER,
        )

        self.package = Package.objects.create(
            name="Booking Package",
            duration_minutes=120,
            base_price=Decimal("150.00"),
            is_active=True,
        )
        self.vehicle = Vehicle.objects.create(
            name="Booking Vehicle",
            organization=self.organization,
            category="vintage",
            city="Hyderabad",
            state="Telangana",
            registration_number="BOOK-TEST-001",
            capacity=4,
            is_active=True,
        )
        self.booking = Booking.objects.create(
            user=self.customer,
            package=self.package,
            vehicle=self.vehicle,
            start_at=timezone.now() + timedelta(days=1),
            end_at=timezone.now() + timedelta(days=1, hours=2),
            total_amount=Decimal("150.00"),
            status=Booking.Status.CREATED,
        )

    def _auth_as(self, email: str, password: str = "Pass@123"):
        token_url = reverse("token_obtain_pair")
        response = self.client.post(token_url, {"email": email, "password": password}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")

    def test_customer_can_create_booking(self):
        self._auth_as("booking-customer@test.com")
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": (timezone.now() + timedelta(days=1)).isoformat(),
            "end_at": (timezone.now() + timedelta(days=1, hours=2)).isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        booking = Booking.objects.get(id=response.data["id"])
        self.assertEqual(booking.user_id, self.customer.id)

    def test_customer_cannot_create_with_invalid_range(self):
        self._auth_as("booking-customer@test.com")
        start_at = timezone.now() + timedelta(days=1)
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": start_at.isoformat(),
            "end_at": start_at.isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_host_cannot_create_booking(self):
        self._auth_as("booking-host@test.com")
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": (timezone.now() + timedelta(days=2)).isoformat(),
            "end_at": (timezone.now() + timedelta(days=2, hours=2)).isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_customer_can_cancel_own_booking(self):
        self._auth_as("booking-customer@test.com")
        url = reverse("booking-cancel", kwargs={"pk": self.booking.id})
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)

    def test_host_can_confirm_booking_for_own_org(self):
        self._auth_as("booking-host@test.com")
        url = reverse("booking-confirm", kwargs={"pk": self.booking.id})
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CONFIRMED)

    def test_customer_cannot_confirm_booking(self):
        self._auth_as("booking-customer@test.com")
        url = reverse("booking-confirm", kwargs={"pk": self.booking.id})
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    # --- Regression tests for the go-live hardening sprint ---

    def test_overlapping_booking_for_same_vehicle_is_rejected(self):
        """
        The self.booking fixture already occupies tomorrow 00:00 → 02:00.
        A second booking covering 01:00 → 03:00 must be rejected with 400,
        not silently coexist. Validates the atomic conflict check we added
        in perform_create.
        """
        other_customer = User.objects.create_user(
            email="booking-customer-2@test.com",
            password="Pass@123",
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )
        self._auth_as("booking-customer-2@test.com")
        overlap_start = self.booking.start_at + timedelta(minutes=30)
        overlap_end = self.booking.end_at + timedelta(hours=1)
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": overlap_start.isoformat(),
            "end_at": overlap_end.isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Booking.objects.filter(vehicle=self.vehicle, user=other_customer).count(),
            0,
        )

    def test_non_overlapping_booking_for_same_vehicle_is_allowed(self):
        self._auth_as("booking-customer@test.com")
        next_day_start = self.booking.end_at + timedelta(hours=2)
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": next_day_start.isoformat(),
            "end_at": (next_day_start + timedelta(hours=2)).isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_server_recomputes_total_amount_ignoring_client_value(self):
        """
        Client cannot override total_amount: the server recomputes
        base_price * days_in_range. Booking spans ~2 days so we expect
        2 * 150 = 300 regardless of the 1.00 the client sends.
        """
        self._auth_as("booking-customer@test.com")
        start = timezone.now() + timedelta(days=5)
        end = start + timedelta(days=1, hours=1)  # ceil → 2 days
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": start.isoformat(),
            "end_at": end.isoformat(),
            "total_amount": "1.00",  # malicious / tampered
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        booking = Booking.objects.get(id=response.data["id"])
        self.assertEqual(booking.total_amount, Decimal("300.00"))

    def test_cancelled_booking_does_not_block_overlapping_booking(self):
        """A cancelled booking should free its time window."""
        self.booking.status = Booking.Status.CANCELLED
        self.booking.save(update_fields=["status"])
        self._auth_as("booking-customer@test.com")
        payload = {
            "vehicle": self.vehicle.id,
            "package": self.package.id,
            "start_at": self.booking.start_at.isoformat(),
            "end_at": self.booking.end_at.isoformat(),
            "total_amount": "150.00",
        }
        response = self.client.post(reverse("booking-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
