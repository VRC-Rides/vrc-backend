"""Approvals: the soonest pickup or deadline first, and a link to another account with the same license number."""

from datetime import timedelta

from django.utils import timezone

from trips.tests import TrustBase
from users.models import DriverLicense
from vrcrides.testing import make_user


class ApprovalsListTests(TrustBase):
    def make_license(self, user, number, status='pending'):
        lic = self.licence(user, status=status)
        DriverLicense.objects.filter(pk=lic.pk).update(license_number=number)
        return lic

    def rows(self):
        self.client.force_authenticate(self.admin)
        data = self.client.get('/api/licenses/', {'status': 'pending'}).json()
        return data['results'] if isinstance(data, dict) else data

    def test_soonest_pickup_first_then_no_booking_last(self):
        later, sooner, none = make_user(), make_user(), make_user()
        for u, days in ((later, 20), (sooner, 5)):
            self.book(user=u, start_days=days)
        la = self.make_license(later, 'AAA1')
        so = self.make_license(sooner, 'BBB2')
        no = self.make_license(none, 'CCC3')
        ids = [r['id'] for r in self.rows()]
        self.assertEqual(ids, [so.id, la.id, no.id])
        by = {r['id']: r for r in self.rows()}
        self.assertIsNotNone(by[so.id]['booking'])
        self.assertIsNone(by[no.id]['booking'])

    def test_rows_carry_the_cars_time_zone(self):
        user = make_user()
        booking = self.book(user=user, start_days=5)
        lic = self.make_license(user, 'ZZZ9')
        row = {r['id']: r for r in self.rows()}[lic.id]
        self.assertEqual(row['booking']['timezone'], booking.vehicle.timezone)
        self.assertTrue(row['booking']['timezone'])

    def test_same_number_on_another_account_links_to_it(self):
        a, b = make_user(first_name='Alex', last_name='One'), make_user(first_name='Bo', last_name='Two')
        la = self.make_license(a, 'SAME123')
        self.make_license(b, 'same123', status='approved')
        solo = self.make_license(make_user(), 'UNIQ9')
        by = {r['id']: r for r in self.rows()}
        dup = by[la.id]['duplicate_accounts']
        self.assertEqual([d['id'] for d in dup], [str(b.pk)])
        self.assertEqual(dup[0]['href'], f'/admin/people/{b.pk}')
        self.assertEqual(by[solo.id]['duplicate_accounts'], [])

    def test_members_never_see_other_accounts(self):
        a, b = make_user(), make_user()
        self.make_license(a, 'SAME123')
        self.make_license(b, 'SAME123')
        self.client.force_authenticate(a)
        data = self.client.get('/api/licenses/').json()
        rows = data['results'] if isinstance(data, dict) else data
        self.assertTrue(all(r.get('duplicate_accounts') == [] for r in rows))
