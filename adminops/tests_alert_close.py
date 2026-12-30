"""Alerts close by themselves when their item is finished or gone; History reads in plain words."""

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase

from adminops.alerts import alert_queryset, alert_row, open_count
from adminops.history_text import ObjectNames, change_text, details_text, technical_text
from adminops.models import AuditLog
from bookings.models import Booking
from notifications.services import alert_admins
from trips.models import DamageClaim
from vrcrides.testing import days_from_now, make_user, owner_with_car


class AlertCloseTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.org, self.car = owner_with_car()
        self.renter = make_user('rae@test.com', first_name='Rae')
        start = days_from_now(-5)
        self.booking = Booking.objects.create(user=self.renter, vehicle=self.car, start_at=start,
                                              end_at=start + timedelta(days=2), status='completed',
                                              total_amount=Decimal('400.00'), currency='USD')
        self.claim = DamageClaim.objects.create(booking=self.booking, opened_by=self.owner, description='Dent',
                                                amount_requested=Decimal('300.00'))

    def alert(self, subject, **meta):
        alert_admins(subject=subject, body='Body..', metadata=meta)
        return alert_queryset().filter(action=f'alert: {subject}').latest('id')

    def row(self, alert):
        return alert_row(alert_queryset().select_related('state').get(pk=alert.pk))

    def test_a_claim_alert_closes_when_the_claim_is_decided_and_the_count_drops(self):
        a = self.alert('Damage claim opened', booking_id=self.booking.id, claim_id=self.claim.id)
        self.assertEqual(open_count(), 1)
        self.claim.status = 'approved'
        self.claim.save(update_fields=['status'])
        self.assertEqual(open_count(), 0)
        row = self.row(a)
        self.assertTrue(row['done'])
        self.assertEqual(row['closed_note'], 'The damage claim was decided.')

    def test_an_alert_whose_item_is_gone_closes_and_never_links_to_a_missing_page(self):
        a = self.alert('Documents to review before a card hold expires', booking_id=self.booking.id)
        self.claim.delete()
        self.booking.delete()
        self.assertEqual(open_count(), 0)
        row = self.row(a)
        self.assertTrue(row['gone'])
        self.assertIsNone(row['link'])
        self.assertEqual(row['closed_note'], 'The booking no longer exists.')

    def test_an_email_alert_closes_when_the_email_is_sent(self):
        from notifications.models import NotificationTask

        task = NotificationTask.objects.create(user=self.renter, channel='email', status='queued',
                                               payload={'event': 'welcome', 'to': 'rae@test.com'})
        a = self.alert('An email could not be sent', notification_id=task.id)
        self.assertEqual(open_count(), 1)
        NotificationTask.objects.filter(pk=task.pk).update(status='sent')
        self.assertEqual(open_count(), 0)
        self.assertTrue(self.row(a)['done'])

    def test_an_alert_still_needing_a_person_stays_open(self):
        self.alert('Damage claim answered', booking_id=self.booking.id, claim_id=self.claim.id)
        self.assertEqual(open_count(), 1)

    def test_no_double_full_stop_in_alert_text(self):
        a = self.alert('Damage claim answered', booking_id=self.booking.id, claim_id=self.claim.id)
        self.assertEqual(self.row(a)['body'], 'Body.')


class HistoryWordsTests(TestCase):
    def test_status_values_read_as_words(self):
        self.assertEqual(change_text('open', 'partly_approved'), 'Status: open, then approved in part')

    def test_claim_payment_is_named_by_its_booking(self):
        from payments.models import ClaimTransfer

        owner, org, car = owner_with_car()
        renter = make_user('rae@test.com')
        start = days_from_now(-5)
        booking = Booking.objects.create(user=renter, vehicle=car, start_at=start, end_at=start + timedelta(days=2),
                                         status='completed', total_amount=Decimal('400.00'), currency='USD')
        claim = DamageClaim.objects.create(booking=booking, opened_by=owner, description='Dent',
                                           amount_requested=Decimal('300.00'), status='approved')
        transfer = ClaimTransfer.objects.create(claim=claim, booking=booking, organization=org,
                                                amount=Decimal('300.00'), currency='USD')
        entry = AuditLog(object_type='claimtransfer', object_id=str(transfer.pk), action='claim_transfer.retry')
        self.assertEqual(ObjectNames([entry]).get('claimtransfer', str(transfer.pk))['label'],
                         f'Claim payment, booking {booking.pk}')

    def test_people_by_name_never_a_long_id(self):
        person = make_user('pat@test.com', first_name='Pat', last_name='Lee')
        entry = AuditLog(object_type='user', object_id=str(person.pk), action='person.suspend')
        self.assertEqual(ObjectNames([entry]).get('user', str(person.pk))['label'], 'Pat Lee')
        gone = '4e038d3e-68cf-4957-a1ce-eb4058b4497b'
        label = ObjectNames([AuditLog(object_type='user', object_id=gone)]).get('user', gone)['label']
        self.assertNotIn(gone, label)

    def test_stripe_and_raw_ids_only_in_technical_details(self):
        meta = {'note': 'Retry after the bank answered.', 'amount': '20.00', 'refund_id': 30,
                'stripe_refund_id': 're_test_13c35afe0e052ed14e46'}
        details = details_text(meta)
        self.assertIn('Note: Retry after the bank answered.', details)
        self.assertNotIn('re_test', details)
        self.assertNotIn('Refund id', details)
        technical = technical_text(meta, 'booking', '79')
        self.assertIn('re_test_13c35afe0e052ed14e46', technical)
        self.assertIn('Refund id: 30', technical)


class ReviewFixTests(AlertCloseTests):
    def test_a_bounce_alert_stays_open_although_the_email_was_sent(self):
        from notifications.models import NotificationTask

        task = NotificationTask.objects.create(user=self.renter, channel='email', status='sent',
                                               payload={'event': 'welcome', 'to': 'rae@test.com'})
        self.alert('An email did not arrive', notification_id=task.id)
        self.assertEqual(open_count(), 1)

    def test_a_payout_currency_mismatch_stays_open_after_the_payout(self):
        from payments.models import Payment

        pay = Payment.objects.create(booking=self.booking, amount=Decimal('400.00'), currency='USD',
                                     status='succeeded', payout_status='paid')
        self.alert('Payout currency mismatch', payment_id=pay.id)
        self.assertEqual(open_count(), 1)
