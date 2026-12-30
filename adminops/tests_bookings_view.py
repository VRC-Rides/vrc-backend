"""Admin bookings list: the default view is what is current and next; the menu number equals the filter."""

from django.urls import reverse
from django.utils import timezone

from bookings.models import Booking
from trips.tests import TrustBase


class AdminBookingsViewTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def ids(self, **params):
        data = self.client.get('/api/bookings/', {'scope': 'all', **params}).json()
        return [b['id'] for b in (data['results'] if isinstance(data, dict) else data)]

    def test_default_current_view_is_nearest_first_and_skips_finished(self):
        far = self.book(start_days=200)
        near = self.book(start_days=3)
        mid = self.book(start_days=40)
        done = self.book(start_days=60)
        Booking.objects.filter(pk=done.pk).update(status='completed')
        Booking.objects.filter(pk__in=[far.pk, near.pk, mid.pk]).update(status='confirmed')
        self.assertEqual(self.ids(view='current'), [near.pk, mid.pk, far.pk])
        self.assertIn(done.pk, self.ids(view='all'))

    def test_needs_action_matches_menu_number_even_with_a_suspended_person(self):
        a = self.book(start_days=5)
        b = self.book(start_days=9)
        c = self.book(start_days=12)
        Booking.objects.filter(pk=a.pk).update(status='requested')
        Booking.objects.filter(pk=b.pk).update(status='held')
        Booking.objects.filter(pk=c.pk).update(status='confirmed')
        # The renter of b is suspended: b is both held and a suspended trip, counted once.
        # c is confirmed, and its owner is suspended: counted too.
        self.renter.suspended_at = timezone.now()
        self.renter.save(update_fields=['suspended_at'])
        shown = self.ids(view='attention')
        number = self.client.get(reverse('admin_counts')).json()['bookings']
        self.assertEqual(number, len(shown))
        self.assertEqual(set(shown), {a.pk, b.pk, c.pk})

    def test_owner_only_request_is_not_admin_work_and_overview_agrees_with_bookings(self):
        a = self.book(start_days=5)
        b = self.book(start_days=9)
        Booking.objects.filter(pk=a.pk).update(status='requested')
        Booking.objects.filter(pk=b.pk).update(status='held')
        counts = self.client.get(reverse('admin_counts')).json()
        self.assertEqual((counts['bookings'], counts['waiting_owner']), (1, 1))
        self.assertEqual(self.ids(view='attention'), [b.pk])
        self.assertEqual(self.ids(view='owner'), [a.pk])
        overview = self.client.get(reverse('admin_overview')).json()
        counts.pop('is_super_admin')
        self.assertEqual(overview['counts'], counts)
        self.assertEqual([r['id'] for r in overview['waiting_for_owner']], [a.pk])
        self.assertIn(b.pk, [u['booking'] for u in overview['urgent']])
        self.assertNotIn(a.pk, [u['booking'] for u in overview['urgent']])


class AdminCurrencyTests(TrustBase):
    def test_car_and_listing_rows_carry_their_currency(self):
        from assets.models import Vehicle

        Vehicle.objects.filter(pk=self.car.pk).update(currency='CAD')
        self.client.force_authenticate(self.admin)
        rows = self.client.get(reverse('admin_cars')).json()['results']
        self.assertEqual({r['id']: r['currency'] for r in rows}[self.car.pk], 'CAD')


class HeldWaitingOnlyForOwnerTests(TrustBase):
    """Booking 15 on QA: card held, documents approved, owner has not answered. Only the owner can act."""

    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)
        type(self.car).objects.filter(pk=self.car.pk).update(instant_book=False, drive_mode='self_drive')
        self.car.refresh_from_db()

    def held_with_documents_approved(self):
        from trips.eligibility import awaiting

        self.licence(self.renter)
        booking = self.book(start_days=6)
        self.hold(booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'held')
        self.assertEqual(awaiting(booking), ['owner'])
        return booking

    def test_held_waiting_only_for_owner_is_not_admin_work(self):
        booking = self.held_with_documents_approved()
        counts = self.client.get(reverse('admin_counts')).json()
        self.assertEqual((counts['bookings'], counts['waiting_owner']), (0, 1))
        data = self.client.get('/api/bookings/', {'scope': 'all', 'view': 'owner'}).json()
        rows = data['results'] if isinstance(data, dict) else data
        self.assertEqual([b['id'] for b in rows], [booking.pk])
        overview = self.client.get(reverse('admin_overview')).json()
        self.assertNotIn(booking.pk, [u['booking'] for u in overview['urgent']])
        self.assertEqual([r['id'] for r in overview['waiting_for_owner']], [booking.pk])
        counts.pop('is_super_admin')
        self.assertEqual(overview['counts'], counts)

    def test_held_waiting_for_a_document_check_stays_admin_work(self):
        booking = self.book(start_days=6)
        self.licence(self.renter, status='pending')
        self.hold(booking)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'held')
        counts = self.client.get(reverse('admin_counts')).json()
        self.assertEqual((counts['bookings'], counts['waiting_owner']), (1, 0))
