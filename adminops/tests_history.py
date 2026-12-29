"""History reads in plain words: no raw codes, no [object Object], names with links, old entries too."""

from django.urls import reverse

from adminops.audit import record
from adminops.history_text import action_label, change_text
from adminops.models import AuditLog
from trips.tests import TrustBase


class HistoryWordsTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def rows(self, **params):
        return self.client.get(reverse('admin_history'), {'admins_only': '0', **params}).json()['results']

    def test_plain_action_names_and_unknown_fallback(self):
        self.assertEqual(action_label('car.hide'), 'Hid a car')
        self.assertEqual(action_label('damage_claim.decide'), 'Decided a damage claim')
        self.assertEqual(action_label('payout.release'), 'Released a payout')
        self.assertEqual(action_label('some_thing.do_it'), 'Do it some thing')
        self.assertNotIn('.', action_label('weird.code_here'))
        self.assertEqual(action_label('alert: Damage claim opened'), 'Alert: Damage claim opened')

    def test_scalar_and_dict_changes_read_plainly(self):
        self.assertEqual(change_text({'value': 'listed'}, {'value': 'hidden'}), 'Status: listed, then hidden')
        self.assertEqual(change_text({}, {'value': 'hidden'}), 'Status: none, then hidden')
        self.assertEqual(change_text({'status': 'open', 'note': 'x'}, {'status': 'approved', 'note': 'x'}),
                         'Status: open, then approved')
        self.assertEqual(change_text({'tags': ['a', 'b']}, {'tags': []}), 'Tags: a, b, then none')
        self.assertEqual(change_text('listed', 'hidden'), 'Status: listed, then hidden')
        self.assertEqual(change_text({}, {}), '')
        self.assertNotIn('object', change_text({'a': {'b': 1}}, {'a': {'b': 2}}))

    def test_car_hide_shows_names_links_and_no_object_text(self):
        record(actor=self.admin, action='car.hide', obj=self.car, before='listed', after='hidden', reason='Test')
        row = self.rows(object_type='vehicle')[0]
        self.assertEqual(row['action_text'], 'Hid a car')
        self.assertEqual(row['change'], 'Status: listed, then hidden')
        self.assertEqual(row['object']['label'], self.car.name)
        self.assertTrue(row['object']['href'].startswith('/admin/cars'))
        self.assertNotIn('[object', str(row))

    def test_person_and_booking_links_use_names(self):
        record(actor=self.admin, action='person.suspend', obj=self.renter, before='active', after='suspended',
               reason='x')
        row = self.rows(object_type='user')[0]
        self.assertIn(self.renter.first_name, row['object']['label'])
        self.assertEqual(row['object']['href'], f'/admin/people/{self.renter.pk}')
        booking = self.book()
        record(actor=self.admin, action='booking.cancel', obj=booking, before='confirmed', after='canceled')
        row = self.rows(object_type='booking')[0]
        self.assertEqual(row['object'], {'label': f'Booking {booking.pk}',
                                         'href': f'/admin/bookings/{booking.pk}'})

    def test_old_entries_with_odd_shapes_still_read(self):
        # Stored before the readable form existed: lists, nested dicts, plain strings in JSON fields.
        AuditLog.objects.create(actor=self.admin, action='payout.release', object_type='payment', object_id='999999',
                                before={'value': 'on hold'}, after={'value': 'released'}, metadata={'x': {'y': 1}})
        AuditLog.objects.create(actor=self.admin, action='old.thing', object_type='nonsense', object_id='5',
                                before=['a', 'b'], after='plain')
        rows = self.rows()
        text = str(rows)
        self.assertNotIn('[object', text)
        by = {r['action']: r for r in rows}
        self.assertEqual(by['payout.release']['change'], 'Status: on hold, then released')
        self.assertEqual(by['payout.release']['object']['label'], 'Payment 999999')
        self.assertEqual(by['old.thing']['action_text'], 'Thing old')
        self.assertEqual(by['old.thing']['object']['label'], 'Nonsense 5')
        self.assertIsNone(by['old.thing']['object']['href'])


class AlertListTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.admin)

    def alert(self, subject, **meta):
        return AuditLog.objects.create(actor=None, action=f'alert: {subject}', metadata={'body': 'Something happened.', **meta})

    def test_count_equals_open_list_and_done_leaves_the_count(self):
        booking = self.book()
        a = self.alert('Documents to review', booking_id=booking.pk)
        self.alert('Dispute opened')
        AuditLog.objects.create(actor=self.admin, action='car.hide')  # not an alert
        counts = self.client.get(reverse('admin_counts')).json()
        listing = self.client.get(reverse('admin_alerts')).json()
        self.assertEqual(counts['alerts'], 2)
        self.assertEqual(listing['count'], 2)
        self.assertEqual(counts['alerts'], len(listing['results']))
        first = [r for r in listing['results'] if r['id'] == a.id][0]
        self.assertEqual(first['link'], {'label': f'Booking {booking.pk}', 'href': f'/admin/bookings/{booking.pk}'})
        self.assertEqual(first['what'], 'Documents to review')
        # Read does not change the number; done does.
        r = self.client.post(reverse('admin_alert_action', args=[a.id, 'read'])).json()
        self.assertTrue(r['read'] and not r['done'])
        self.assertEqual(self.client.get(reverse('admin_counts')).json()['alerts'], 2)
        r = self.client.post(reverse('admin_alert_action', args=[a.id, 'done'])).json()
        self.assertEqual(r['open_count'], 1)
        self.assertEqual(self.client.get(reverse('admin_counts')).json()['alerts'], 1)
        self.assertEqual(self.client.get(reverse('admin_alerts')).json()['count'], 1)
        done = self.client.get(reverse('admin_alerts'), {'state': 'done'}).json()
        self.assertEqual([x['id'] for x in done['results']], [a.id])
        self.client.post(reverse('admin_alert_action', args=[a.id, 'reopen']))
        self.assertEqual(self.client.get(reverse('admin_counts')).json()['alerts'], 2)

    def test_claim_link_and_members_refused(self):
        a = self.alert('Damage claim opened', claim_id=8, booking_id=84)
        row = self.client.get(reverse('admin_alerts')).json()['results'][0]
        self.assertEqual(row['link'], {'label': 'Damage claim 8', 'href': '/admin/claims/8'})
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.get(reverse('admin_alerts')).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_alert_action', args=[a.id, 'done'])).status_code, 403)
