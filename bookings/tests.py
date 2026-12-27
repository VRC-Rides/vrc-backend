"""
Booking API tests, ported to the one-account marketplace model.

Behaviour changes versus the pre-marketplace versions are noted per test.
Fixture change for all: the car now has a daily rate and photo and the owner is
approved with payouts enabled (the listing gate requires it); the old `Package`
is no longer the price source.
"""

from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from bookings.models import BlockedDate, Booking
from bookings.services import create_booking
from payments.models import Payment
from vrcrides.testing import StripeMixin, days_from_now, make_user, owner_with_car


class BookingFlowTests(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user('booking-admin@test.com', admin=True)
        self.customer = make_user('booking-customer@test.com')
        self.host, self.organization, self.vehicle = owner_with_car(daily_rate='150.00')
        start = days_from_now(1)
        self.booking = create_booking(user=self.customer, vehicle=self.vehicle, start_at=start,
                                      end_at=start + timedelta(hours=2))

    def _auth_as(self, user):
        self.client.force_authenticate(user)

    def test_customer_can_create_booking(self):
        # Fixed test data: the old payload overlapped self.booking (same window),
        # which the double-booking check correctly rejected with 400.
        self._auth_as(self.customer)
        start = days_from_now(4)
        payload = {
            'vehicle': self.vehicle.id,
            'start_at': start.isoformat(),
            'end_at': (start + timedelta(hours=2)).isoformat(),
            'total_amount': '150.00',
        }
        response = self.client.post(reverse('booking-list'), payload, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        booking = Booking.objects.get(id=response.data['id'])
        self.assertEqual(booking.user_id, self.customer.id)
        self.assertEqual(booking.currency, 'USD')

    def test_customer_can_create_booking_by_dates_in_car_timezone(self):
        self._auth_as(self.customer)
        start = (timezone.now() + timedelta(days=12)).date()
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_date': start.isoformat(),
            'end_date': (start + timedelta(days=3)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['days'], 3)
        self.assertEqual(response.data['timezone'], 'America/Boise')
        from zoneinfo import ZoneInfo

        booking = Booking.objects.get(pk=response.data['id'])
        self.assertEqual(booking.start_at.astimezone(ZoneInfo('America/Boise')).hour, 10)

    def test_customer_cannot_create_with_invalid_range(self):
        self._auth_as(self.customer)
        start_at = days_from_now(1)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_at': start_at.isoformat(), 'end_at': start_at.isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_host_cannot_create_booking(self):
        # Changed: anyone can rent, but nobody can book their own car.
        self._auth_as(self.host)
        start = days_from_now(2)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_at': start.isoformat(),
            'end_at': (start + timedelta(hours=2)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('own car', str(response.data))

    def test_owner_can_rent_someone_elses_car(self):
        _, _, other_car = owner_with_car(daily_rate='90.00')
        self._auth_as(self.host)
        start = days_from_now(6)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': other_car.id, 'start_at': start.isoformat(), 'end_at': (start + timedelta(days=1)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)

    def test_customer_can_cancel_own_booking(self):
        self._auth_as(self.customer)
        response = self.client.post(reverse('booking-cancel', kwargs={'pk': self.booking.id}), {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)
        self.assertEqual(self.booking.cancelled_by, 'renter')

    def test_host_can_confirm_booking_for_own_org(self):
        # Changed (brief item 9): owners can no longer confirm; only a successful
        # payment confirms. The endpoint now refuses and the status is unchanged.
        self._auth_as(self.host)
        response = self.client.post(reverse('booking-confirm', kwargs={'pk': self.booking.id}), {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.AWAITING_PAYMENT)

    def test_customer_cannot_confirm_booking(self):
        # Changed: refused for everyone (400) rather than role-based 403.
        self._auth_as(self.customer)
        response = self.client.post(reverse('booking-confirm', kwargs={'pk': self.booking.id}), {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.AWAITING_PAYMENT)

    def test_overlapping_booking_for_same_vehicle_is_rejected(self):
        other_customer = make_user('booking-customer-2@test.com')
        self._auth_as(other_customer)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id,
            'start_at': (self.booking.start_at + timedelta(minutes=30)).isoformat(),
            'end_at': (self.booking.end_at + timedelta(hours=1)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Booking.objects.filter(vehicle=self.vehicle, user=other_customer).count(), 0)

    def test_non_overlapping_booking_for_same_vehicle_is_allowed(self):
        self._auth_as(self.customer)
        next_start = self.booking.end_at + timedelta(hours=2)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_at': next_start.isoformat(),
            'end_at': (next_start + timedelta(hours=2)).isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    def test_server_recomputes_total_amount_ignoring_client_value(self):
        # Changed: price comes from the car's daily rate (150), not a package.
        self._auth_as(self.customer)
        start = days_from_now(5)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_at': start.isoformat(),
            'end_at': (start + timedelta(days=1, hours=1)).isoformat(), 'total_amount': '1.00',
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        booking = Booking.objects.get(id=response.data['id'])
        self.assertEqual(booking.total_amount, Decimal('300.00'))

    def test_cancelled_booking_does_not_block_overlapping_booking(self):
        Booking.objects.filter(pk=self.booking.pk).update(status=Booking.Status.CANCELLED)
        self._auth_as(self.customer)
        response = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_at': self.booking.start_at.isoformat(),
            'end_at': self.booking.end_at.isoformat(),
        }, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)

    def test_quote_endpoint_returns_server_breakdown(self):
        # Changed: quote is per car (vehicle param), carries currency, never shows commission.
        start = days_from_now(3)
        response = self.client.get(reverse('booking-quote'), {
            'vehicle': self.vehicle.id, 'start_at': start.isoformat(),
            'end_at': (start + timedelta(days=1, hours=1)).isoformat(),
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['days'], 2)
        self.assertEqual(response.data['total'], '300.00')
        self.assertEqual(response.data['currency'], 'USD')
        self.assertEqual(response.data['tax'], '0.00')
        self.assertNotIn('commission_amount', response.data)

    def test_weekend_rate_and_minimum_days(self):
        self.vehicle.weekend_rate = Decimal('250.00')
        self.vehicle.min_days = 2
        self.vehicle.save()
        today = timezone.now().date()
        friday = today + timedelta(days=(4 - today.weekday()) % 7 + 7)
        res = self.client.get(reverse('booking-quote'), {
            'vehicle': self.vehicle.id, 'start_date': friday.isoformat(),
            'end_date': (friday + timedelta(days=3)).isoformat(),
        })
        self.assertEqual(res.data['weekend_days'], 2)
        self.assertEqual(res.data['subtotal'], '650.00')  # Fri 150 + Sat 250 + Sun 250
        self._auth_as(self.customer)
        one_day = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_date': friday.isoformat(),
            'end_date': (friday + timedelta(days=1)).isoformat(),
        }, format='json')
        self.assertEqual(one_day.status_code, 400)
        self.assertIn('minimum', str(one_day.data))

    def test_blocked_dates_reject_booking_and_hide_from_search(self):
        start = (timezone.now() + timedelta(days=20)).date()
        BlockedDate.objects.create(vehicle=self.vehicle, start_date=start, end_date=start + timedelta(days=2))
        self._auth_as(self.customer)
        res = self.client.post(reverse('booking-list'), {
            'vehicle': self.vehicle.id, 'start_date': (start + timedelta(days=1)).isoformat(),
            'end_date': (start + timedelta(days=4)).isoformat(),
        }, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('blocked', str(res.data))
        search = self.client.get(reverse('vehicle-list'), {
            'start_date': start.isoformat(), 'end_date': (start + timedelta(days=1)).isoformat()})
        self.assertNotIn(self.vehicle.id, [v['id'] for v in search.data['results']])

    def test_price_snapshot_survives_car_edits(self):
        self.vehicle.daily_rate = Decimal('999.00')
        self.vehicle.cancellation_policy = 'strict'
        self.vehicle.save()
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.daily_rate, Decimal('150.00'))
        self.assertEqual(self.booking.cancellation_policy, 'flexible')

    def test_trip_photo_is_the_small_copy_when_there_is_one(self):
        image = self.vehicle.images.first()
        image.versions = {'480': 'vehicles/x/photo_480.jpg', '960': 'vehicles/x/photo_960.jpg'}
        image.save(update_fields=['versions'])
        self._auth_as(self.customer)
        rows = self.client.get(reverse('booking-list'), {'as': 'renter'}).data
        self.assertTrue(rows[0]['vehicle_image'].endswith('vehicles/x/photo_480.jpg'), rows[0]['vehicle_image'])

    def test_list_is_scoped_to_renter_and_owner_sides(self):
        stranger = make_user()
        self._auth_as(stranger)
        self.assertEqual(self.client.get(reverse('booking-list')).data, [])
        self.assertEqual(self.client.get(reverse('booking-detail', args=[self.booking.id])).status_code, 404)
        self._auth_as(self.host)
        ids = [b['id'] for b in self.client.get(reverse('booking-list'), {'as': 'owner'}).data]
        self.assertEqual(ids, [self.booking.id])
        self.assertEqual(self.client.get(reverse('booking-list'), {'as': 'renter'}).data, [])
        detail = self.client.get(reverse('booking-detail', args=[self.booking.id])).data
        self.assertEqual(detail['viewer_role'], 'owner')
        self.assertIsNone(detail['user_email'])  # renter email shared only after confirmation
        self._auth_as(self.customer)
        detail = self.client.get(reverse('booking-detail', args=[self.booking.id])).data
        self.assertNotIn('owner_payout_amount', detail)
        self.assertIsNone(detail['pickup'])  # pickup instructions only after confirmation


class AbandonedBookingSweepTests(StripeMixin, APITestCase):
    """The old 15-minute sweep of `created` bookings is replaced by `expire_bookings`
    (60-minute payment window, PaymentIntent cancelled first)."""

    def setUp(self):
        super().setUp()
        self.customer = make_user('sweep-customer@test.com')
        self.host, self.org, self.vehicle = owner_with_car(daily_rate='150.00')

    def _make_booking(self, *, window_left_minutes: int) -> Booking:
        start = days_from_now(3)
        booking = create_booking(user=self.customer, vehicle=self.vehicle, start_at=start,
                                 end_at=start + timedelta(hours=2))
        Booking.objects.filter(pk=booking.pk).update(
            expires_at=timezone.now() + timedelta(minutes=window_left_minutes)
        )
        booking.refresh_from_db()
        return booking

    def test_old_unpaid_created_booking_is_cancelled(self):
        # Changed: unpaid bookings now end as `expired` (not `cancelled`) once the
        # 60-minute payment window passes.
        from bookings.tasks import expire_bookings

        old = self._make_booking(window_left_minutes=-1)
        stats = expire_bookings()
        old.refresh_from_db()
        self.assertEqual(old.status, Booking.Status.EXPIRED)
        self.assertEqual(stats['unpaid_expired'], 1)

    def test_recent_booking_is_not_cancelled(self):
        from bookings.tasks import expire_bookings

        recent = self._make_booking(window_left_minutes=30)
        expire_bookings()
        recent.refresh_from_db()
        self.assertEqual(recent.status, Booking.Status.AWAITING_PAYMENT)

    def test_booking_with_pending_payment_is_not_cancelled(self):
        # Fixed: the test was missing its `Payment` import (NameError).
        # Changed (brief item 6): a pending payment only protects the booking while
        # its payment window is open. After that the intent is cancelled at Stripe
        # and the booking expires (covered in payments.tests_money Item06).
        from bookings.tasks import expire_bookings

        booking = self._make_booking(window_left_minutes=30)
        Payment.objects.create(
            customer=self.customer, organization=self.org, booking=booking,
            amount=Decimal('150.00'), currency='USD', status=Payment.Status.PENDING,
            gateway=Payment.Gateway.STRIPE, transaction_id='pi_pending_sweep',
        )
        expire_bookings()
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.AWAITING_PAYMENT)
        self.assertEqual(self.stripe.count('cancel_intent'), 0)
