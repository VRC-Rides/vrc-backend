"""
Upload safety (review finding: stored XSS through private documents).

A file is accepted only if its bytes are an allowed type, whatever name or
content type the browser sends; stored names never keep a risky extension; and
downloads are served with a type derived from the bytes, sandboxed.
"""

import os
import shutil
import tempfile
from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APITestCase

from assets.models import VehicleImage
from users.models import DriverLicense
from vrcrides.testing import make_user, owner_with_car, open_documents

from vrcrides.testing import REAL_PNG as PNG  # noqa: E402
HTML = b'<html><script>fetch("/api/payments/1/refund/",{method:"POST"})</script></html>'


class UploadSafetyTests(APITestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix='vrc-uploads-')
        override = override_settings(PRIVATE_MEDIA_ROOT=f'{tmp}/private', MEDIA_ROOT=f'{tmp}/media')
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, tmp, True)
        self.user = make_user()
        self.admin = make_user(admin=True)

    def _licence(self, front):
        self.client.force_authenticate(self.user)
        return self.client.post('/api/licenses/', {
            'legal_name': 'A Person', 'license_number': 'L123456', 'issuing_country': 'US', 'issuing_region': 'ID',
            'expiry_date': str(date.today() + timedelta(days=400)), 'date_of_birth': '1980-01-01',
            'front_image': front,
        }, format='multipart')

    def test_html_disguised_as_png_is_rejected(self):
        res = self._licence(SimpleUploadedFile('x.html', HTML, content_type='image/png'))
        self.assertEqual(res.status_code, 400, res.data)
        self.assertFalse(DriverLicense.objects.exists())

    def test_html_with_no_content_type_is_rejected(self):
        res = self._licence(SimpleUploadedFile('x.png', HTML, content_type=''))
        self.assertEqual(res.status_code, 400, res.data)

    def test_real_image_with_risky_name_is_stored_and_served_safely(self):
        res = self._licence(SimpleUploadedFile('evil.html', PNG, content_type='image/png'))
        self.assertEqual(res.status_code, 201, res.data)
        stored = DriverLicense.objects.get().front_image.name
        self.assertFalse(stored.endswith('.html'), stored)
        self.client.force_authenticate(self.admin)
        lic_id = res.data['id']
        download = self.client.get(f'/api/licenses/{lic_id}/document/front_image/')
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download['Content-Type'], 'image/png')
        self.assertIn('sandbox', download['Content-Security-Policy'])
        self.assertEqual(download['X-Content-Type-Options'], 'nosniff')
        # Re-encoded without metadata, so not byte-identical: same image, still a PNG.
        import io

        from PIL import Image

        served = Image.open(io.BytesIO(b''.join(download.streaming_content)))
        original = Image.open(io.BytesIO(PNG))
        self.assertEqual((served.format, served.size), ('PNG', original.size))
        self.assertEqual(list(served.convert('RGB').getdata()), list(original.convert('RGB').getdata()))

    def test_vehicle_photo_must_be_an_image_and_gets_a_random_name(self):
        owner, _, car = owner_with_car(photo=False)
        self.client.force_authenticate(owner)
        bad = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                               {'image': SimpleUploadedFile('a.png', HTML, content_type='image/png')},
                               format='multipart')
        self.assertEqual(bad.status_code, 400)
        good = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                {'image': SimpleUploadedFile('My Name Plate.html', PNG, content_type='image/png')},
                                format='multipart')
        self.assertEqual(good.status_code, 201, good.data)
        name = os.path.basename(VehicleImage.objects.get(vehicle=car).image.name)
        self.assertNotIn('Name', name)
        self.assertTrue(name.endswith('.png'), name)


class VerificationCarriesOverTests(APITestCase):
    def test_identity_approved_before_first_car_makes_the_new_organization_verified(self):
        from users.models import KYCProfile
        from vrcrides.access import personal_organization_for

        owner = make_user()
        admin = make_user(admin=True)
        kyc = KYCProfile.objects.create(user=owner, document_type='passport', document_number='P1')
        self.client.force_authenticate(admin)
        open_documents(self.client, 'kyc', kyc.id)
        self.assertEqual(self.client.post(f'/api/kyc/{kyc.id}/approve/', {}, format='json').status_code, 200)
        owner.refresh_from_db()
        self.assertTrue(personal_organization_for(owner).is_verified)
