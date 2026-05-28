from datetime import datetime
from io import BytesIO

from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from assets.models import Package, Vehicle, VehicleImage
from bookings.models import Booking
from organizations.models import Organization, OrganizationMember


class VehiclePublicBrowseTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email="vehicle-admin@test.com",
            password="Pass@123",
        )
        self.organization = Organization.objects.create(
            name="SEO Fleet Org",
            owner=self.admin,
            is_verified=True,
        )
        self.vehicle_ny = Vehicle.objects.create(
            name="NY Skyline Ride",
            organization=self.organization,
            category="SUV",
            city="New York",
            state="NY",
            registration_number="NY-SEO-001",
            capacity=4,
            is_active=True,
        )
        self.vehicle_other = Vehicle.objects.create(
            name="Austin Ride",
            organization=self.organization,
            category="SUV",
            city="Austin",
            state="TX",
            registration_number="TX-SEO-002",
            capacity=4,
            is_active=True,
        )
        self.package = Package.objects.create(
            name="Sunset Tour",
            description="Test package",
            duration_minutes=60,
            base_price="100.00",
            is_active=True,
        )

    def test_anonymous_vehicle_list_returns_200(self):
        response = self.client.get("/api/vehicles/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_anonymous_vehicle_detail_returns_200(self):
        response = self.client.get(f"/api/vehicles/{self.vehicle_ny.id}/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_anonymous_vehicle_create_is_forbidden(self):
        payload = {
            "name": "Unauthorized Vehicle",
            "organization": self.organization.id,
            "category": "Sedan",
            "city": "Miami",
            "state": "FL",
            "registration_number": "FL-UNAUTH-001",
            "capacity": 4,
            "is_active": True,
        }
        response = self.client.post("/api/vehicles/", payload, format="json")
        self.assertIn(response.status_code, {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN})

    def test_city_filter_is_case_insensitive_and_normalizes_whitespace(self):
        response = self.client.get("/api/vehicles/?city=  new   york  ")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["id"], self.vehicle_ny.id)
        self.assertEqual(response.data[0]["city"], "New York")

    def test_date_filter_excludes_overlapping_booked_vehicle(self):
        Booking.objects.create(
            user=self.admin,
            package=self.package,
            vehicle=self.vehicle_ny,
            start_at=timezone.make_aware(datetime(2026, 3, 10, 10, 0)),
            end_at=timezone.make_aware(datetime(2026, 3, 10, 12, 0)),
            status=Booking.Status.CONFIRMED,
            total_amount="100.00",
        )

        response = self.client.get("/api/vehicles/?start_date=2026-03-10&end_date=2026-03-10")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        returned_ids = [item["id"] for item in response.data]
        self.assertNotIn(self.vehicle_ny.id, returned_ids)
        self.assertIn(self.vehicle_other.id, returned_ids)

    def test_date_filter_combines_with_city_filter(self):
        Booking.objects.create(
            user=self.admin,
            package=self.package,
            vehicle=self.vehicle_ny,
            start_at=timezone.make_aware(datetime(2026, 3, 10, 10, 0)),
            end_at=timezone.make_aware(datetime(2026, 3, 10, 12, 0)),
            status=Booking.Status.CONFIRMED,
            total_amount="100.00",
        )

        response = self.client.get("/api/vehicles/?city=new%20york&start_date=2026-03-10&end_date=2026-03-10")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 0)


class VehicleImageUploadTests(APITestCase):
    """Regression coverage for the MIME/size/count validation added to
    VehicleViewSet.add_image during the go-live hardening sprint."""

    def setUp(self):
        self.host = User.objects.create_user(
            email="img-host@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.US,
        )
        self.organization = Organization.objects.create(
            name="Image Test Org",
            owner=self.host,
            is_verified=True,
        )
        OrganizationMember.objects.create(
            user=self.host,
            organization=self.organization,
            role=OrganizationMember.Role.OWNER,
        )
        self.vehicle = Vehicle.objects.create(
            name="Image Test Car",
            organization=self.organization,
            category="vintage",
            city="Austin",
            state="TX",
            registration_number="IMG-TEST-1",
            capacity=4,
            is_active=True,
        )

    def _auth_as_host(self):
        token_url = reverse("token_obtain_pair")
        response = self.client.post(
            token_url, {"email": self.host.email, "password": "Pass@123"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")

    def _png_bytes(self, size_bytes: int = 100) -> bytes:
        # Minimal valid 1x1 PNG header + pad to requested size.
        png_header = b"\x89PNG\r\n\x1a\n" + b"\x00" * (size_bytes - 8)
        return png_header[:size_bytes] if size_bytes >= 8 else png_header

    def test_valid_image_upload_succeeds(self):
        self._auth_as_host()
        upload = SimpleUploadedFile(
            "car.png", self._png_bytes(500), content_type="image/png",
        )
        url = reverse("vehicle-add-image", kwargs={"pk": self.vehicle.id})
        response = self.client.post(url, {"image": upload}, format="multipart")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(VehicleImage.objects.filter(vehicle=self.vehicle).count(), 1)

    def test_non_image_mime_is_rejected(self):
        self._auth_as_host()
        upload = SimpleUploadedFile(
            "evil.exe", b"MZ\x90\x00" * 100, content_type="application/x-msdownload",
        )
        url = reverse("vehicle-add-image", kwargs={"pk": self.vehicle.id})
        response = self.client.post(url, {"image": upload}, format="multipart")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VehicleImage.objects.filter(vehicle=self.vehicle).count(), 0)

    def test_oversize_image_is_rejected(self):
        """Cap is 5MB by default. Send 6MB to trip the guard."""
        self._auth_as_host()
        oversized = SimpleUploadedFile(
            "huge.png",
            self._png_bytes(6 * 1024 * 1024),
            content_type="image/png",
        )
        url = reverse("vehicle-add-image", kwargs={"pk": self.vehicle.id})
        response = self.client.post(url, {"image": oversized}, format="multipart")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VehicleImage.objects.filter(vehicle=self.vehicle).count(), 0)

    def test_per_vehicle_image_count_cap_is_enforced(self):
        """Cap is 20 by default. Seed 20 images, the 21st must fail."""
        for i in range(20):
            VehicleImage.objects.create(
                vehicle=self.vehicle,
                image=SimpleUploadedFile(f"existing-{i}.png", b"\x89PNG", content_type="image/png"),
                position=i,
            )
        self._auth_as_host()
        upload = SimpleUploadedFile("one-more.png", self._png_bytes(500), content_type="image/png")
        url = reverse("vehicle-add-image", kwargs={"pk": self.vehicle.id})
        response = self.client.post(url, {"image": upload}, format="multipart")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VehicleImage.objects.filter(vehicle=self.vehicle).count(), 20)
