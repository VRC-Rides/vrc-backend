from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from users.models import KYCProfile


class KYCSubmissionTests(APITestCase):
    """Regression coverage for the host-side KYC submit endpoint added in the
    go-live hardening sprint. Hosts must be able to POST their own profile;
    they must not be able to impersonate another user; admin actions must
    remain admin-only."""

    def setUp(self):
        self.admin = User.objects.create_user(
            email="kyc-admin@test.com",
            password="Pass@123",
            role=User.Role.ADMIN,
            country=User.Country.US,
            is_staff=True,
        )
        self.host = User.objects.create_user(
            email="kyc-host@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.IN,
        )
        self.other_host = User.objects.create_user(
            email="kyc-host-other@test.com",
            password="Pass@123",
            role=User.Role.HOST_STAFF,
            country=User.Country.IN,
        )
        self.customer = User.objects.create_user(
            email="kyc-customer@test.com",
            password="Pass@123",
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )

    def _auth_as(self, email: str, password: str = "Pass@123"):
        token_url = reverse("token_obtain_pair")
        response = self.client.post(token_url, {"email": email, "password": password}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")

    def test_host_can_submit_own_kyc(self):
        self._auth_as("kyc-host@test.com")
        payload = {"document_type": "aadhaar", "document_number": "1234-5678-9012"}
        response = self.client.post(reverse("kycprofile-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        profile = KYCProfile.objects.get(user=self.host)
        self.assertEqual(profile.status, KYCProfile.Status.PENDING)
        self.assertEqual(profile.document_type, "aadhaar")

    def test_user_field_is_forced_from_request(self):
        """Even if the client sends user=<other_host.id>, the server must
        attach the profile to request.user. This blocks impersonation."""
        self._auth_as("kyc-host@test.com")
        payload = {
            "user": self.other_host.id,
            "document_type": "passport",
            "document_number": "AB1234567",
        }
        response = self.client.post(reverse("kycprofile-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertFalse(KYCProfile.objects.filter(user=self.other_host).exists())
        self.assertTrue(KYCProfile.objects.filter(user=self.host).exists())

    def test_status_cannot_be_set_by_client(self):
        """Clients must never be able to pre-approve their own KYC."""
        self._auth_as("kyc-host@test.com")
        payload = {
            "document_type": "passport",
            "document_number": "AB1234567",
            "status": KYCProfile.Status.APPROVED,
        }
        response = self.client.post(reverse("kycprofile-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        profile = KYCProfile.objects.get(user=self.host)
        self.assertEqual(profile.status, KYCProfile.Status.PENDING)

    def test_duplicate_submission_is_rejected(self):
        KYCProfile.objects.create(
            user=self.host,
            document_type="aadhaar",
            document_number="1111-2222-3333",
        )
        self._auth_as("kyc-host@test.com")
        payload = {"document_type": "passport", "document_number": "AB1234567"}
        response = self.client.post(reverse("kycprofile-list"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_host_can_read_own_via_me(self):
        KYCProfile.objects.create(
            user=self.host,
            document_type="aadhaar",
            document_number="1111-2222-3333",
        )
        self._auth_as("kyc-host@test.com")
        response = self.client.get(reverse("kycprofile-me"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["document_type"], "aadhaar")

    def test_host_cannot_list_others_kyc(self):
        KYCProfile.objects.create(
            user=self.other_host,
            document_type="aadhaar",
            document_number="9999-8888-7777",
        )
        self._auth_as("kyc-host@test.com")
        response = self.client.get(reverse("kycprofile-list"))
        # Host can hit list (it's filtered to their own); they should only see
        # what's theirs, not the other host's profile.
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data if isinstance(response.data, list) else response.data.get("results", [])
        for row in results:
            self.assertNotEqual(row["user"], self.other_host.id)

    def test_customer_cannot_submit_kyc_for_someone_else(self):
        """A customer hitting the endpoint creates their own profile (which is
        probably not what we want for v1, but more importantly: never someone
        else's). This is the strict invariant we test."""
        self._auth_as("kyc-customer@test.com")
        payload = {"user": self.host.id, "document_type": "ssn", "document_number": "123-45-6789"}
        response = self.client.post(reverse("kycprofile-list"), payload, format="json")
        # Either created-as-self (201) or refused (4xx). The key invariant is
        # that the *host's* profile is not the one written.
        self.assertFalse(KYCProfile.objects.filter(user=self.host).exists())

    def test_admin_approve_promotes_kyc_and_user(self):
        profile = KYCProfile.objects.create(
            user=self.host,
            document_type="passport",
            document_number="AB1234567",
        )
        self._auth_as("kyc-admin@test.com")
        response = self.client.post(
            reverse("kycprofile-approve", kwargs={"pk": profile.id}), {}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        profile.refresh_from_db()
        self.host.refresh_from_db()
        self.assertEqual(profile.status, KYCProfile.Status.APPROVED)
        self.assertTrue(self.host.is_kyc_verified)

    def test_non_admin_cannot_approve(self):
        profile = KYCProfile.objects.create(
            user=self.host,
            document_type="passport",
            document_number="AB1234567",
        )
        self._auth_as("kyc-host@test.com")
        response = self.client.post(
            reverse("kycprofile-approve", kwargs={"pk": profile.id}), {}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
