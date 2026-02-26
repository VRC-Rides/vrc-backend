from datetime import datetime

from rest_framework import status
from rest_framework.test import APITestCase
from django.utils import timezone

from accounts.models import User
from assets.models import Vehicle
from assets.models import Package
from bookings.models import Booking
from organizations.models import Organization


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
