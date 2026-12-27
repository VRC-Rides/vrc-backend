"""A car with no photos stays private; a car with 20 photos: the 21st is refused, the order can be changed."""

import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from vrcrides.testing import REAL_PNG, owner_with_car


class PhotoLimitAndOrderTests(APITestCase):
    def setUp(self):
        media = tempfile.mkdtemp(prefix='vrc-media-')
        override = override_settings(MEDIA_ROOT=media, PRIVATE_MEDIA_ROOT=media + '-p')
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, media, True)
        self.owner, self.org, self.car = owner_with_car(photo=False)

    def upload(self):
        return self.client.post(f'/api/vehicles/{self.car.id}/add_image/', {
            'image': SimpleUploadedFile('p.png', REAL_PNG, 'image/png')}, format='multipart')

    def test_car_without_photos_is_not_public_and_owner_still_sees_it(self):
        self.assertEqual(self.client.get(f'/api/vehicles/{self.car.id}/').status_code, 404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(f'/api/vehicles/{self.car.id}/').status_code, 200)
        listed = self.client.get('/api/vehicles/', {'scope': 'mine'})
        self.assertEqual(listed.status_code, 200)

    def test_twenty_photos_then_the_next_is_refused_and_order_changes(self):
        self.client.force_authenticate(self.owner)
        ids = []
        for _ in range(20):
            res = self.upload()
            self.assertEqual(res.status_code, 201, res.data)
            ids.append(res.data['id'])
        res = self.upload()
        self.assertEqual(res.status_code, 400)
        self.assertIn('at most 20', str(res.data))
        reordered = self.client.post(f'/api/vehicles/{self.car.id}/images/reorder/', {'order': ids[::-1]}, format='json')
        self.assertEqual(reordered.status_code, 200, reordered.data)
        self.assertEqual([i['id'] for i in reordered.data], ids[::-1])
        self.client.force_authenticate(None)
        public = self.client.get(f'/api/vehicles/{self.car.id}/')
        self.assertEqual(public.status_code, 200)
        self.assertEqual([i['id'] for i in public.data['images']], ids[::-1])
