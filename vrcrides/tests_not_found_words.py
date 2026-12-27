"""A missing or not-yours item answers in plain words, never with the database's model name."""
from rest_framework.test import APITestCase

from vrcrides.testing import make_user


class NotFoundWordsTests(APITestCase):
    def test_missing_booking_says_not_found_plainly(self):
        self.client.force_authenticate(make_user('nobody.here@example.com'))
        res = self.client.get('/api/bookings/999999/')
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['detail'], 'We could not find this. It may have been removed, or it is not yours.')
        self.assertNotIn('matches the given query', str(res.data))
