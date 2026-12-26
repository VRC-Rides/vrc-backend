"""Search results come in pages; photos come in several sizes."""

import io
import shutil
import tempfile

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from assets.geo_tasks import locate_vehicle
from assets.models import Vehicle, VehicleImage
from marketplace.models import SaleListing, SaleListingImage
from vrcrides.imaging import build_versions
from vrcrides.testing import make_car, make_org, make_user


def jpeg(width=2000, height=1500):
    out = io.BytesIO()
    Image.effect_noise((width, height), 60).convert('RGB').save(out, 'JPEG', quality=80)
    return out.getvalue()


class VehiclePagesTests(APITestCase):
    def setUp(self):
        self.org = make_org(make_user())
        self.cars = [make_car(self.org, model=f'Model{i:02d}', daily_rate=str(100 + i)) for i in range(30)]

    def test_first_page_is_24_with_count_and_next(self):
        data = self.client.get('/api/vehicles/').data
        self.assertEqual(data['count'], 30)
        self.assertEqual(len(data['results']), 24)
        self.assertIn('offset=24', data['next'])
        self.assertIsNone(data['previous'])

    def test_pages_do_not_overlap_and_cover_everything(self):
        first = self.client.get('/api/vehicles/', {'limit': 24}).data
        second = self.client.get('/api/vehicles/', {'limit': 24, 'offset': 24}).data
        self.assertEqual(len(second['results']), 6)
        self.assertIsNone(second['next'])
        ids = [r['id'] for r in first['results'] + second['results']]
        self.assertEqual(len(set(ids)), 30)
        self.assertEqual(set(ids), {c.id for c in self.cars})

    def test_count_follows_filters_and_paging_keeps_them(self):
        params = {'price_min': '120', 'limit': 5}
        data = self.client.get('/api/vehicles/', params).data
        self.assertEqual(data['count'], 10)
        self.assertEqual(len(data['results']), 5)
        self.assertTrue(all(float(r['daily_rate']) >= 120 for r in data['results']))
        rest = self.client.get('/api/vehicles/', {**params, 'offset': 5}).data
        self.assertEqual(len(rest['results']), 5)
        self.assertEqual(len({r['id'] for r in data['results'] + rest['results']}), 10)

    def test_page_size_is_capped(self):
        data = self.client.get('/api/vehicles/', {'limit': 5000}).data
        self.assertLessEqual(len(data['results']), 100)
        self.assertEqual(data['count'], 30)

    def test_distance_search_pages_nearest_first(self):
        for car in self.cars:
            locate_vehicle(car.pk)
        data = self.client.get('/api/vehicles/', {'near': 'Boise', 'limit': 10}).data
        self.assertEqual(data['count'], 30)
        km = [r['distance_km'] for r in data['results']]
        self.assertEqual(km, sorted(km))

    def test_pins_cover_every_match_and_are_light(self):
        for car in self.cars:
            locate_vehicle(car.pk)
        pins = self.client.get('/api/vehicles/pins/', {'price_min': '120'}).data
        self.assertEqual(len(pins), 10)
        self.assertEqual(set(pins[0]), {'id', 'name', 'daily_rate', 'currency', 'approx_latitude', 'approx_longitude'})


class SalePagesTests(APITestCase):
    def test_sale_listings_come_in_pages(self):
        owner = make_user()
        org = make_org(owner)
        for i in range(30):
            SaleListing.objects.create(organization=org, created_by=owner, year=1960 + i, make='Ford', model='F100',
                                       asking_price='10000', country='US', state='ID', city='Boise', status='active')
        data = self.client.get('/api/sale-listings/').data
        self.assertEqual((data['count'], len(data['results'])), (30, 24))
        more = self.client.get('/api/sale-listings/', {'offset': 24}).data
        self.assertEqual(len(more['results']), 6)
        self.assertEqual(len({r['id'] for r in data['results'] + more['results']}), 30)
        self.assertEqual(self.client.get('/api/sale-listings/', {'year_min': 1980}).data['count'], 10)


class PhotoVersionsTests(APITestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.media, True)
        self.owner = make_user()
        self.org = make_org(self.owner)

    def test_upload_makes_three_smaller_webp_copies_and_the_api_lists_them(self):
        car = make_car(self.org, photo=False)
        self.client.force_authenticate(self.owner)
        response = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                    {'image': SimpleUploadedFile('a.jpg', jpeg(), 'image/jpeg')}, format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        image = VehicleImage.objects.get(vehicle=car)
        self.assertEqual(set(image.versions), {'480', '960', '1600'})
        for width, name in image.versions.items():
            with image.image.storage.open(name, 'rb') as handle:
                opened = Image.open(handle)
                self.assertEqual((opened.format, opened.width), ('WEBP', int(width)))
        data = response.data
        self.assertTrue(data['thumb'].endswith('_480.webp'))
        self.assertTrue(data['medium'].endswith('_960.webp'))
        self.assertTrue(data['large'].endswith('_1600.webp'))
        self.assertEqual(data['srcset'].count(' '), 5)  # three "url 480w" pairs, separated by ", "
        self.assertNotIn('_480', data['url'])
        listed = self.client.get(f'/api/vehicles/{car.id}/').data['images'][0]
        self.assertEqual(listed['thumb'], data['thumb'])

    def test_removing_a_photo_removes_its_copies(self):
        car = make_car(self.org, photo=False)
        self.client.force_authenticate(self.owner)
        image_id = self.client.post(f'/api/vehicles/{car.id}/add_image/',
                                    {'image': SimpleUploadedFile('a.jpg', jpeg(), 'image/jpeg')},
                                    format='multipart').data['id']
        image = VehicleImage.objects.get(pk=image_id)
        names = list(image.versions.values())
        self.client.post(f'/api/vehicles/{car.id}/images/{image_id}/remove/')
        self.assertFalse(any(image.image.storage.exists(n) for n in names))

    def test_sale_photo_gets_copies_too(self):
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, year=1970, make='Ford',
                                             model='F100', asking_price='1000', country='US', state='ID', city='Boise')
        self.client.force_authenticate(self.owner)
        response = self.client.post(f'/api/sale-listings/{listing.id}/add_image/',
                                    {'image': SimpleUploadedFile('a.jpg', jpeg(), 'image/jpeg')}, format='multipart')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data['thumb'].endswith('_480.webp'))
        self.assertEqual(set(SaleListingImage.objects.get(listing=listing).versions), {'480', '960', '1600'})

    def test_small_photo_only_gets_smaller_copies_and_falls_back_to_the_original(self):
        car = make_car(self.org, photo=False)
        row = VehicleImage.objects.create(vehicle=car, image=ContentFile(jpeg(700, 500), name='small.jpg'))
        row.versions = build_versions(row.image)
        row.save()
        self.assertEqual(set(row.versions), {'480'})
        data = self.client.get(f'/api/vehicles/{car.id}/').data['images'][0]
        self.assertTrue(data['thumb'].endswith('_480.webp'))
        self.assertEqual(data['medium'], data['url'])
        self.assertEqual(data['large'], data['url'])

    def test_backfill_fills_old_photos_and_can_run_twice(self):
        car = make_car(self.org, photo=False)
        row = VehicleImage.objects.create(vehicle=car, image=ContentFile(jpeg(), name='old.jpg'))
        self.assertEqual(row.versions, {})
        call_command('make_photo_versions', stdout=io.StringIO())
        row.refresh_from_db()
        self.assertEqual(set(row.versions), {'480', '960', '1600'})
        first = dict(row.versions)
        out = io.StringIO()
        call_command('make_photo_versions', stdout=out)
        row.refresh_from_db()
        self.assertEqual(row.versions, first)
        self.assertIn('0 photos', out.getvalue())

    def test_backfill_second_run_skips_photos_narrower_than_the_largest_copy(self):
        # A 1200 px photo gets 480 and 960 copies only; a second run must not open it again.
        car = make_car(self.org, photo=False)
        row = VehicleImage.objects.create(vehicle=car, image=ContentFile(jpeg(1200, 900), name='mid.jpg'))
        call_command('make_photo_versions', stdout=io.StringIO())
        row.refresh_from_db()
        self.assertEqual(set(row.versions), {'480', '960'})
        out = io.StringIO()
        call_command('make_photo_versions', stdout=out)
        self.assertIn('copies for 0 photos', out.getvalue())

    def test_photo_with_no_file_still_serialises(self):
        car = make_car(self.org)
        data = self.client.get(f'/api/vehicles/{car.id}/').data['images'][0]
        self.assertEqual(data['thumb'], data['url'])
        self.assertEqual(data['srcset'], '')
