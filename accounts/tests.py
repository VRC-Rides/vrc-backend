from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from organizations.models import Organization, OrganizationMember


class CookieAuthEndpointsTests(APITestCase):
    def setUp(self):
        self.password = "Pass@123"
        self.user = User.objects.create_user(
            email="cookie-user@test.com",
            password=self.password,
            role=User.Role.CUSTOMER,
            country=User.Country.US,
        )
        self.organization = Organization.objects.create(
            name="Cookie Org",
            owner=self.user,
            is_verified=True,
        )
        OrganizationMember.objects.create(
            user=self.user,
            organization=self.organization,
            role=OrganizationMember.Role.OWNER,
        )

    def test_login_sets_access_and_refresh_cookies(self):
        response = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": self.password},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["ok"], True)
        self.assertEqual(response.data["user"]["email"], self.user.email)
        self.assertIn("access", response.cookies)
        self.assertIn("refresh", response.cookies)
        self.assertTrue(response.cookies["access"]["httponly"])
        self.assertTrue(response.cookies["refresh"]["httponly"])

    def test_me_returns_401_without_cookies(self):
        unauth = self.client.get("/api/auth/me/")
        self.assertEqual(unauth.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_me_returns_200_with_access_cookie(self):
        login = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": self.password},
            format="json",
        )
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        self.client.cookies = login.cookies

        me = self.client.get("/api/auth/me/")
        self.assertEqual(me.status_code, status.HTTP_200_OK)
        self.assertEqual(me.data["email"], self.user.email)
        # Changed: no customer/host roles; every non-admin account is a "member".
        self.assertEqual(me.data["role"], "member")
        self.assertTrue(me.data["is_owner"])
        self.assertEqual(me.data["country"], self.user.country)
        self.assertEqual(len(me.data["organizations"]), 1)
        self.assertEqual(me.data["organizations"][0]["organization_id"], self.organization.id)
        self.assertEqual(me.data["organizations"][0]["organization_name"], self.organization.name)
        self.assertEqual(me.data["organizations"][0]["member_role"], OrganizationMember.Role.OWNER)

    def test_refresh_rotates_access_cookie(self):
        login = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": self.password},
            format="json",
        )
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        old_access = login.cookies["access"].value
        self.client.cookies = login.cookies

        refresh = self.client.post("/api/auth/refresh/", {}, format="json")
        self.assertEqual(refresh.status_code, status.HTTP_200_OK)
        self.assertEqual(refresh.data["ok"], True)
        self.assertIn("access", refresh.cookies)
        self.assertNotEqual(refresh.cookies["access"].value, old_access)

    def test_logout_succeeds_without_cookies(self):
        """Logout without prior login must not raise (e.g. delete_cookie must not receive invalid params)."""
        response = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["ok"], True)

    def test_logout_clears_auth_cookies(self):
        login = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": self.password},
            format="json",
        )
        self.assertEqual(login.status_code, status.HTTP_200_OK)
        self.client.cookies = login.cookies

        logout = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(logout.status_code, status.HTTP_200_OK)
        self.assertEqual(logout.data["ok"], True)
        self.assertIn("access", logout.cookies)
        self.assertIn("refresh", logout.cookies)
        self.assertEqual(logout.cookies["access"].value, "")
        self.assertEqual(logout.cookies["refresh"].value, "")


class MeEndpointTests(__import__('rest_framework.test', fromlist=['APITestCase']).APITestCase):
    """Short sign-up: phone and country are filled in later on /api/users/me/."""

    def test_patch_own_phone_and_country_only(self):
        from vrcrides.testing import make_user

        user = make_user(country='US')
        self.client.force_authenticate(user)
        res = self.client.patch('/api/users/me/', {'phone_number': '+12085550123', 'country': 'CA',
                                                   'role': 'admin', 'email': 'x@example.com'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        user.refresh_from_db()
        self.assertEqual((user.phone_number, user.country), ('+12085550123', 'CA'))
        self.assertNotEqual(user.role, 'admin')
        self.assertNotEqual(user.email, 'x@example.com')
        self.assertEqual(self.client.patch('/api/users/me/', {'country': 'IN'}, format='json').status_code, 400)
