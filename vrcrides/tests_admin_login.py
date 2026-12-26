"""The Django admin login is limited like the app's own login, so passwords can't be guessed at speed."""
from django.core.cache import cache
from django.test import TestCase, override_settings

from vrcrides.testing import make_user


@override_settings(ADMIN_LOGIN_ATTEMPTS='5/15m')
class AdminLoginLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_user('staff@test.com', admin=True)

    def attempt(self, password, ip='203.0.113.9'):
        return self.client.post('/admin/login/?next=/admin/', {'username': 'staff@test.com', 'password': password},
                                REMOTE_ADDR=ip)

    def test_wrong_passwords_are_stopped_after_the_limit(self):
        for _ in range(5):
            self.assertEqual(self.attempt('wrong').status_code, 200)  # the form again, with an error
        response = self.attempt('wrong')
        self.assertEqual(response.status_code, 429)
        self.assertIn('Retry-After', response)
        # Even the right password waits until the window passes.
        self.assertEqual(self.attempt('Pass@12345').status_code, 429)

    def test_another_person_elsewhere_is_not_blocked(self):
        for _ in range(6):
            self.attempt('wrong')
        make_user('other.staff@test.com', admin=True)
        response = self.client.post('/admin/login/?next=/admin/', {'username': 'other.staff@test.com',
                                    'password': 'Pass@12345'}, REMOTE_ADDR='198.51.100.7')
        self.assertEqual(response.status_code, 302)

    def test_right_password_signs_in_and_the_page_still_opens(self):
        self.assertEqual(self.attempt('Pass@12345').status_code, 302)
        self.assertEqual(self.client.get('/admin/login/').status_code, 302)  # already signed in

    def test_the_same_account_from_many_addresses_is_stopped_too(self):
        for n in range(5):
            self.attempt('wrong', ip=f'192.0.2.{n + 1}')
        self.assertEqual(self.attempt('wrong', ip='192.0.2.99').status_code, 429)
