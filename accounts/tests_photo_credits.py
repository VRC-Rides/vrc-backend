"""Public photo credits: demo photos are credited only while those demo cars are on the site."""

import os
import shutil
import tempfile
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from assets.models import Vehicle


class PhotoCreditsTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_no_demo_cars_means_no_demo_credits(self):
        res = self.client.get(reverse('photo_credits'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data, {'demo': []})

    def test_demo_photos_are_credited_with_author_source_licence_and_changes(self):
        tmp = tempfile.mkdtemp(prefix='vrc-credits-')
        self.addCleanup(shutil.rmtree, tmp, True)
        with override_settings(MEDIA_ROOT=tmp, ENVIRONMENT='development'), \
                patch.dict(os.environ, {'ALLOW_DEMO_SEED': 'yes'}):
            call_command('seed_demo_data', verbosity=0)
        demo = self.client.get(reverse('photo_credits')).data['demo']
        corvette = next(c for c in demo if c['car'] == '1977 Chevrolet Corvette')
        self.assertEqual(len(corvette['photos']), 4)
        photo = corvette['photos'][0]
        self.assertEqual(photo['author'], 'Cjp24')
        self.assertTrue(photo['source_url'].startswith('https://commons.wikimedia.org/'))
        self.assertTrue(photo['licence'] and photo['licence_url'].startswith('http'))
        self.assertIn('WebP', photo['changes'])

        # A demo car taken off the site is no longer credited.
        Vehicle.objects.filter(make='Chevrolet', year=1977, registration_number__startswith='DEMO-').update(
            is_active=False)
        demo = self.client.get(reverse('photo_credits')).data['demo']
        self.assertFalse(any(c['car'] == '1977 Chevrolet Corvette' for c in demo))
