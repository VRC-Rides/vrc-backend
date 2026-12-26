"""
Extra routes for browser end-to-end tests, used only by `manage.py e2e_server` (DEBUG and
E2E_FAKE_STRIPE=1): read the emails the API "sent" and move a booking's dates, so a test can
reach the check-in window without waiting. Never part of the normal URL configuration.
"""

import json
from datetime import timedelta

from django.conf import settings
from django.core import mail
from django.http import Http404, JsonResponse
from django.urls import path
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .urls import urlpatterns as base_patterns


def _guard():
    import os

    if not settings.DEBUG or os.getenv('E2E_FAKE_STRIPE') != '1':
        raise Http404()


def outbox(request):
    _guard()
    to = request.GET.get('to', '').lower()
    rows = [{'to': m.to, 'subject': m.subject, 'body': m.body, 'html': (m.alternatives[0][0] if m.alternatives else '')}
            for m in getattr(mail, 'outbox', []) if not to or to in [a.lower() for a in m.to]]
    return JsonResponse({'messages': rows})


@csrf_exempt
def shift_booking(request):
    """POST {booking_id, hours_until_pickup, nights?}: set pickup this many hours from now."""
    _guard()
    from bookings.models import Booking

    data = json.loads(request.body or '{}')
    start = timezone.now() + timedelta(hours=float(data['hours_until_pickup']))
    nights = int(data.get('nights', 2))
    Booking.objects.filter(pk=data['booking_id']).update(start_at=start, end_at=start + timedelta(days=nights))
    return JsonResponse({'ok': True})


@csrf_exempt
def run_jobs(request):
    """POST: run the scheduled jobs a test waits for (expire unpaid bookings, advance trips)."""
    _guard()
    from bookings.tasks import advance_trips, expire_bookings

    return JsonResponse({'expire': expire_bookings(), 'advance': advance_trips()})


def _org_of(email):
    from accounts.models import User
    from organizations.models import Organization

    return Organization.objects.filter(owner=User.objects.get(email=email)).first()


@csrf_exempt
def make_car_view(request):
    """POST {owner?, make?, model?, country?, instant?, policy?, rate?, deposit?, photos?}: a fresh car of
    a demo owner, with `photos` real pictures (0 = none), so a test never shares dates with another."""
    _guard()
    from django.core.files.base import ContentFile

    from assets.models import VehicleImage
    from vrcrides.imaging import build_versions
    from vrcrides.testing import REAL_PNG, make_car

    data = json.loads(request.body or '{}')
    org = _org_of(data.get('owner', 'owner@example.com'))
    car = make_car(
        org, make=data.get('make', 'Pontiac'), model=data.get('model', 'Firebird'), year=int(data.get('year', 1977)),
        daily_rate=str(data.get('rate', '150.00')), deposit=str(data.get('deposit', '0')),
        instant=bool(data.get('instant', True)), policy=data.get('policy', 'flexible'),
        country=data.get('country'), photo=False, drive_mode='self_drive',
    )
    for i in range(int(data.get('photos', 1))):
        vi = VehicleImage(vehicle=car, position=i + 1)
        vi.image.save(f'e2e-{car.id}-{i}.png', ContentFile(REAL_PNG), save=True)
        vi.versions = build_versions(vi.image)
        vi.save(update_fields=['versions'])
    return JsonResponse({'id': car.id, 'name': car.name})


@csrf_exempt
def make_listing_view(request):
    """POST {owner?, title?, price?, country?}: a fresh published car for sale with one photo."""
    _guard()
    from django.core.files.base import ContentFile

    from marketplace.models import SaleListing, SaleListingImage
    from vrcrides.testing import REAL_PNG

    data = json.loads(request.body or '{}')
    email = data.get('owner', 'owner@example.com')
    org = _org_of(email)
    country = data.get('country', 'US')
    listing = SaleListing.objects.create(
        organization=org, created_by=org.owner, year=1977, make='Ford', model=data.get('model', 'Bronco'),
        title=data.get('title', '1977 Ford Bronco'), asking_price=data.get('price', '30000'), negotiable=True,
        vin='E2E1977000012345', country=country, state='ON' if country == 'CA' else 'ID',
        city='Toronto' if country == 'CA' else 'Boise', currency='CAD' if country == 'CA' else 'USD',
        status=SaleListing.Status.ACTIVE, published_at=timezone.now(), title_status='clean',
        description='Two owners, original paint.', transmission='manual', mileage=84000,
    )
    image = SaleListingImage(listing=listing, position=1)
    image.image.save(f'e2e-sale-{listing.id}.png', ContentFile(REAL_PNG), save=True)
    return JsonResponse({'id': listing.id})


@csrf_exempt
def verify_user(request):
    """POST {email}: mark a new account's email confirmed, as if its link was opened."""
    _guard()
    from accounts.models import User

    data = json.loads(request.body or '{}')
    User.objects.filter(email=data['email']).update(email_verified_at=timezone.now())
    return JsonResponse({'ok': True})


@csrf_exempt
def retire(request):
    """POST {cars: [ids], listings: [ids]}: switch the test's own cars and listings off, so they drop out of every
    search list that other specs read."""
    _guard()
    from assets.models import Vehicle
    from marketplace.models import SaleListing

    data = json.loads(request.body or '{}')
    Vehicle.objects.filter(pk__in=data.get('cars', [])).update(is_active=False)
    SaleListing.objects.filter(pk__in=data.get('listings', []), status=SaleListing.Status.ACTIVE).update(
        status=SaleListing.Status.WITHDRAWN)
    return JsonResponse({'ok': True})


urlpatterns = [
    path('__e2e__/retire/', retire),
    path('__e2e__/make-car/', make_car_view),
    path('__e2e__/make-listing/', make_listing_view),
    path('__e2e__/verify-user/', verify_user),
    path('__e2e__/outbox/', outbox),
    path('__e2e__/shift-booking/', shift_booking),
    path('__e2e__/run-jobs/', run_jobs),
] + base_patterns
