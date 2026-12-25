"""Public credits for demo catalogue photos (GET /api/photo-credits/).

Demo photos come from Wikimedia Commons under licences that need credit. They are credited only
while the demo car is actually on the site, so production (which never has demo data) returns an
empty list. Site photos (home page, about) are credited by the web app itself.
"""

import json
from functools import lru_cache

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.management.commands.seed_demo_data import CATALOGUE
from assets.models import Vehicle
from marketplace.models import SaleListing

BASE_CHANGES = 'Resized to 1400 px on the long side, converted to WebP, metadata removed.'


@lru_cache(maxsize=1)
def _manifest():
    return json.loads((CATALOGUE / 'manifest.json').read_text(encoding='utf-8'))


def _on_site(entry, cars, listings):
    key = (entry['year'], entry['make'], entry['model'])
    return key in cars or key in listings


class PhotoCreditsView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        cars = set(Vehicle.objects.filter(registration_number__startswith='DEMO-', is_active=True)
                   .values_list('year', 'make', 'model'))
        listings = set(SaleListing.objects.filter(vin__startswith='DEMO', status__in=[
            SaleListing.Status.ACTIVE, SaleListing.Status.UNDER_OFFER]).values_list('year', 'make', 'model'))
        demo = []
        if cars or listings:
            for entry in _manifest():
                if not _on_site(entry, cars, listings):
                    continue
                demo.append({
                    'car': f"{entry['year']} {entry['make']} {entry['model']}",
                    'photos': [{
                        'number': i,
                        'author': p['author'],
                        'source_url': p['source_url'],
                        'licence': p['licence'],
                        'licence_url': p['licence_url'],
                        'changes': f"{BASE_CHANGES} {p['changes']}".strip() if p.get('changes') else BASE_CHANGES,
                    } for i, p in enumerate(entry['photos'], start=1)],
                })
        return Response({'demo': demo})
