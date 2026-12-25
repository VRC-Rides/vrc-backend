"""File storage: photo cleaning, S3 public/private buckets, signed links, moving files, retention."""

import io
import os
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal

import boto3
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from moto import mock_aws
from PIL import Image
from rest_framework.test import APITestCase

from assets.models import VehicleImage
from bookings.models import Booking
from trips.models import TripCheck, TripPhoto
from users.models import DriverLicense
from vrcrides.storage import clean_photo, private_storage
from vrcrides.testing import days_from_now, make_user, owner_with_car


def jpeg_with_gps(size=(4000, 3000), orientation=None):
    image = Image.new('RGB', size, (180, 40, 40))
    exif = Image.Exif()
    exif[0x010F] = 'PhoneMaker'
    if orientation:
        exif[0x0112] = orientation
    gps = exif.get_ifd(0x8825)
    gps[1] = 'N'
    gps[2] = (43.0, 37.0, 1.0)
    gps[3] = 'W'
    gps[4] = (116.0, 12.0, 1.0)
    out = io.BytesIO()
    image.save(out, 'JPEG', exif=exif, quality=90)
    return out.getvalue()


def _no_metadata(data: bytes):
    image = Image.open(io.BytesIO(data))
    return len(image.getexif()) == 0 and b'Exif' not in data[:4096] and 'icc_profile' not in image.info


class CleanPhotoTests(TestCase):
    def test_resizes_and_removes_location_metadata(self):
        raw = jpeg_with_gps()
        self.assertFalse(_no_metadata(raw))
        cleaned = clean_photo(SimpleUploadedFile('IMG_0001.jpg', raw, content_type='image/jpeg'), max_side=2048)
        data = cleaned.read()
        image = Image.open(io.BytesIO(data))
        self.assertEqual(max(image.size), 2048)
        self.assertEqual(image.format, 'JPEG')
        self.assertTrue(_no_metadata(data))
        self.assertEqual(cleaned.name, 'photo.jpg')

    def test_rotation_is_applied_before_metadata_is_dropped(self):
        raw = jpeg_with_gps(size=(400, 200), orientation=6)  # camera held sideways
        image = Image.open(clean_photo(SimpleUploadedFile('a.jpg', raw), max_side=2048))
        self.assertEqual(image.size, (200, 400))

    def test_small_png_with_transparency_stays_png(self):
        out = io.BytesIO()
        Image.new('RGBA', (300, 200), (0, 0, 0, 0)).save(out, 'PNG')
        cleaned = clean_photo(SimpleUploadedFile('a.png', out.getvalue()), max_side=2048)
        image = Image.open(cleaned)
        self.assertEqual((image.format, image.size), ('PNG', (300, 200)))

    def test_not_an_image(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            clean_photo(SimpleUploadedFile('a.jpg', b'\xff\xd8\xff' + b'garbage' * 20), max_side=2048)


class UploadCleaningTests(APITestCase):
    def setUp(self):
        self._media = tempfile.mkdtemp(prefix='vrc-media-')
        self._private = tempfile.mkdtemp(prefix='vrc-private-')
        override = override_settings(MEDIA_ROOT=self._media, PRIVATE_MEDIA_ROOT=self._private)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self._media, True)
        self.addCleanup(shutil.rmtree, self._private, True)

    def test_car_photo_upload_is_resized_and_stripped(self):
        owner, org, car = owner_with_car(photo=False)
        self.client.force_authenticate(owner)
        response = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                    {'image': SimpleUploadedFile('IMG.jpg', jpeg_with_gps(), 'image/jpeg')},
                                    format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        stored = VehicleImage.objects.get(vehicle=car).image
        with stored.open('rb') as handle:
            data = handle.read()
        self.assertTrue(_no_metadata(data))
        self.assertEqual(max(Image.open(io.BytesIO(data)).size), 2048)

    def test_large_phone_photo_is_accepted_because_it_is_downsized(self):
        owner, org, car = owner_with_car(photo=False)
        self.client.force_authenticate(owner)
        noisy = Image.effect_noise((4000, 3000), 120).convert('RGB')
        out = io.BytesIO()
        noisy.save(out, 'JPEG', quality=100)
        self.assertGreater(len(out.getvalue()), 5 * 1024 * 1024)
        response = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                    {'image': SimpleUploadedFile('big.jpg', out.getvalue(), 'image/jpeg')},
                                    format='multipart')
        self.assertEqual(response.status_code, 201, response.data)

    def test_licence_photo_loses_location_metadata(self):
        user = make_user()
        self.client.force_authenticate(user)
        response = self.client.post('/api/licenses/', {
            'legal_name': 'Rita Renter', 'license_number': 'D1234567', 'issuing_country': 'US', 'issuing_region': 'ID',
            'expiry_date': str(timezone.now().date() + timedelta(days=900)), 'date_of_birth': '1990-01-01',
            'front_image': SimpleUploadedFile('front.jpg', jpeg_with_gps(size=(800, 600)), 'image/jpeg'),
        }, format='multipart')
        self.assertIn(response.status_code, (200, 201), response.data)
        licence = DriverLicense.objects.get(user=user)
        with licence.front_image.open('rb') as handle:
            self.assertTrue(_no_metadata(handle.read()))


S3_SETTINGS = dict(
    STORAGE_BACKEND='s3',
    S3_PUBLIC_BUCKET='vrc-public-test', S3_PRIVATE_BUCKET='vrc-private-test', S3_REGION='us-east-1',
    S3_SIGNED_URL_SECONDS=300, S3_ENDPOINT_URL='', S3_PUBLIC_CUSTOM_DOMAIN='',
)


def _s3_storages():
    from vrcrides.storage import build_storages

    return build_storages(**{k: v for k, v in S3_SETTINGS.items()})


@mock_aws
class S3StorageTests(APITestCase):
    def setUp(self):
        os.environ.setdefault('AWS_ACCESS_KEY_ID', 'testing')
        os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'testing')
        self.s3 = boto3.client('s3', region_name='us-east-1')
        self.s3.create_bucket(Bucket='vrc-public-test')
        self.s3.create_bucket(Bucket='vrc-private-test')
        override = override_settings(STORAGES=_s3_storages(), **S3_SETTINGS)
        override.enable()
        self.addCleanup(override.disable)

    def test_private_files_go_to_the_private_bucket_encrypted(self):
        name = private_storage.save('license/x/doc.jpg', ContentFile(b'\xff\xd8\xff' + b'1' * 50))
        head = self.s3.head_object(Bucket='vrc-private-test', Key=name)
        self.assertEqual(head['ServerSideEncryption'], 'AES256')
        with self.assertRaises(Exception):
            self.s3.head_object(Bucket='vrc-public-test', Key=name)

    def test_car_photos_go_to_the_public_bucket_with_plain_urls(self):
        owner, org, car = owner_with_car(photo=False)
        self.client.force_authenticate(owner)
        response = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                    {'image': SimpleUploadedFile('a.jpg', jpeg_with_gps(size=(600, 400)), 'image/jpeg')},
                                    format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        key = VehicleImage.objects.get(vehicle=car).image.name
        self.s3.head_object(Bucket='vrc-public-test', Key=key)
        url = VehicleImage.objects.get(vehicle=car).image.url
        self.assertNotIn('Signature', url)
        self.assertNotIn('X-Amz', url)

    def test_private_download_is_a_short_lived_link_after_the_permission_check(self):
        user = make_user()
        licence = DriverLicense.objects.create(
            user=user, legal_name='R', license_number='D1', issuing_country='US', issuing_region='ID',
            expiry_date=timezone.now().date() + timedelta(days=900), date_of_birth='1990-01-01')
        licence.front_image.save('f.jpg', ContentFile(b'\xff\xd8\xff' + b'1' * 50))
        stranger = make_user()
        self.client.force_authenticate(stranger)
        url = f'/api/licenses/{licence.id}/document/front_image/'
        self.assertIn(self.client.get(url).status_code, (403, 404))
        self.client.force_authenticate(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        location = response['Location']
        self.assertIn('vrc-private-test', location)
        self.assertIn('X-Amz-Expires=300', location)
        self.assertIn('response-content-disposition', location)
        self.assertEqual(response['Cache-Control'], 'private, no-store')


@mock_aws
class MoveFilesCommandTests(TestCase):
    def setUp(self):
        os.environ.setdefault('AWS_ACCESS_KEY_ID', 'testing')
        os.environ.setdefault('AWS_SECRET_ACCESS_KEY', 'testing')
        self.s3 = boto3.client('s3', region_name='us-east-1')
        self.s3.create_bucket(Bucket='vrc-public-test')
        self.s3.create_bucket(Bucket='vrc-private-test')
        self._media = tempfile.mkdtemp(prefix='vrc-media-')
        self._private = tempfile.mkdtemp(prefix='vrc-private-')
        self.addCleanup(shutil.rmtree, self._media, True)
        self.addCleanup(shutil.rmtree, self._private, True)
        os.makedirs(os.path.join(self._media, 'vehicles', '1'))
        with open(os.path.join(self._media, 'vehicles', '1', 'a.jpg'), 'wb') as f:
            f.write(b'\xff\xd8\xffpublic')
        os.makedirs(os.path.join(self._private, 'license', 'u'))
        with open(os.path.join(self._private, 'license', 'u', 'b.jpg'), 'wb') as f:
            f.write(b'\xff\xd8\xffprivate')

    def test_moves_local_files_to_the_right_buckets_and_is_rerunnable(self):
        with override_settings(STORAGES=_s3_storages(), MEDIA_ROOT=self._media, PRIVATE_MEDIA_ROOT=self._private,
                               **S3_SETTINGS):
            call_command('move_files_to_storage', '--dry-run', stdout=io.StringIO())
            self.assertEqual(self.s3.list_objects_v2(Bucket='vrc-public-test').get('KeyCount'), 0)
            out = io.StringIO()
            call_command('move_files_to_storage', stdout=out)
            self.assertIn('Copied 2', out.getvalue())
            self.s3.head_object(Bucket='vrc-public-test', Key='vehicles/1/a.jpg')
            head = self.s3.head_object(Bucket='vrc-private-test', Key='license/u/b.jpg')
            self.assertEqual(head['ServerSideEncryption'], 'AES256')
            out = io.StringIO()
            call_command('move_files_to_storage', stdout=out)
            self.assertIn('Copied 0', out.getvalue())
            self.assertIn('already there 2', out.getvalue())
        self.assertTrue(os.path.exists(os.path.join(self._private, 'license', 'u', 'b.jpg')))  # never deletes

    def test_refuses_without_s3(self):
        from django.core.management.base import CommandError

        with override_settings(STORAGE_BACKEND='local'):
            with self.assertRaises(CommandError):
                call_command('move_files_to_storage', stdout=io.StringIO())


class RetentionTests(TestCase):
    def setUp(self):
        self._private = tempfile.mkdtemp(prefix='vrc-private-')
        override = override_settings(PRIVATE_MEDIA_ROOT=self._private)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self._private, True)
        owner, org, self.car = owner_with_car()
        self.renter = make_user()

    def _trip_with_photo(self, *, days_ago, status=Booking.Status.COMPLETED):
        start = days_from_now(-days_ago - 2)
        booking = Booking.objects.create(user=self.renter, vehicle=self.car, start_at=start,
                                         end_at=start + timedelta(days=2), status=status,
                                         total_amount=Decimal('100'), currency='USD')
        check = TripCheck.objects.create(booking=booking, kind=TripCheck.Kind.values[0], party='renter',
                                         odometer=1, fuel_level=50)
        photo = TripPhoto(check_record=check)
        photo.image.save('p.jpg', ContentFile(b'\xff\xd8\xff1'))
        return booking, photo

    def test_off_by_default(self):
        from vrcrides.retention import purge_expired_private_files

        _, photo = self._trip_with_photo(days_ago=4000)
        self.assertEqual(purge_expired_private_files(), {'enabled': False, 'deleted': 0})
        self.assertTrue(TripPhoto.objects.filter(pk=photo.pk).exists())

    def test_deletes_trip_photos_older_than_the_window_only(self):
        from vrcrides.retention import purge_expired_private_files

        _, old = self._trip_with_photo(days_ago=400)
        _, recent = self._trip_with_photo(days_ago=10)
        old_path = old.image.path
        with override_settings(PRIVATE_FILE_RETENTION_DAYS=365):
            result = purge_expired_private_files()
        self.assertEqual(result['deleted'], 1)
        self.assertFalse(TripPhoto.objects.filter(pk=old.pk).exists())
        self.assertFalse(os.path.exists(old_path))
        self.assertTrue(TripPhoto.objects.filter(pk=recent.pk).exists())

    def test_keeps_files_while_a_claim_is_open(self):
        from trips.models import DamageClaim
        from vrcrides.retention import purge_expired_private_files

        booking, old = self._trip_with_photo(days_ago=400)
        DamageClaim.objects.create(booking=booking, description='x', amount_requested=Decimal('10'))
        with override_settings(PRIVATE_FILE_RETENTION_DAYS=365):
            self.assertEqual(purge_expired_private_files()['deleted'], 0)
        self.assertTrue(TripPhoto.objects.filter(pk=old.pk).exists())

    def test_dry_run_command(self):
        self._trip_with_photo(days_ago=400)
        out = io.StringIO()
        with override_settings(PRIVATE_FILE_RETENTION_DAYS=365):
            call_command('purge_private_files', '--dry-run', stdout=out)
        self.assertIn('Would delete 1', out.getvalue())
        self.assertEqual(TripPhoto.objects.count(), 1)


class LocalDevelopmentStorageTests(TestCase):
    def test_local_disk_is_the_default(self):
        from django.conf import settings

        self.assertEqual(settings.STORAGE_BACKEND, 'local')
        self.assertIn('FileSystemStorage', settings.STORAGES['default']['BACKEND'])

    def test_settings_refuse_s3_without_buckets(self):
        from django.core.exceptions import ImproperlyConfigured

        from vrcrides.storage import build_storages

        with self.assertRaises(ImproperlyConfigured):
            build_storages(STORAGE_BACKEND='s3', S3_PUBLIC_BUCKET='', S3_PRIVATE_BUCKET='x', S3_REGION='us-east-1')


