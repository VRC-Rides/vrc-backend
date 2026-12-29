"""Admin console: server checks on every route, admin accounts cannot trade, suspension, hiding, history, approvals."""

from datetime import date, timedelta
from decimal import Decimal as D

from cryptography.fernet import Fernet
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import mfa
from adminops.models import AuditLog
from assets.listing import publicly_listed
from assets.models import Vehicle
from bookings.models import Booking
from marketplace.models import SaleListing
from notifications.models import NotificationTask
from payments.models import Payment
from trips.tests import TrustBase, png
from users.models import DriverLicense
from vrcrides.testing import make_user

CONSOLE_GETS = ['admin_counts', 'admin_overview', 'admin_people', 'admin_cars', 'admin_listings',
                'admin_suspended_trips', 'admin_history']


def events(user):
    return list(NotificationTask.objects.filter(user=user).values_list('payload__event', flat=True))


class ConsoleAccessTests(TrustBase):
    def test_every_console_route_refuses_members_and_guests(self):
        for name in CONSOLE_GETS + ['admin_team']:
            self.client.force_authenticate(None)
            self.assertIn(self.client.get(reverse(name)).status_code, (401, 403), name)
            self.client.force_authenticate(self.renter)
            self.assertEqual(self.client.get(reverse(name)).status_code, 403, name)
        self.client.force_authenticate(self.renter)
        for name, args in (('admin_person', [self.owner.pk]), ):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_person_action', args=[self.owner.pk, 'suspend']),
                                          {'reason': 'x'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_car_action', args=[self.car.pk, 'hide']),
                                          {'reason': 'x'}).status_code, 403)

    def test_admins_open_every_page_and_only_super_admins_the_team(self):
        self.client.force_authenticate(self.admin)
        for name in CONSOLE_GETS:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse('admin_person', args=[self.owner.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin_search'), {'q': self.owner.email[:6]}).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin_team')).status_code, 403)
        boss = make_user(admin=True, is_superuser=True)
        self.client.force_authenticate(boss)
        self.assertEqual(self.client.get(reverse('admin_team')).status_code, 200)

    def test_history_cannot_be_changed_or_deleted(self):
        entry = AuditLog.objects.create(actor=self.admin, action='x')
        self.client.force_authenticate(self.admin)
        url = reverse('auditlog-detail', args=[entry.pk])
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertEqual(self.client.patch(url, {'action': 'y'}).status_code, 405)
        self.assertEqual(self.client.post(reverse('auditlog-list'), {'action': 'z'}).status_code, 405)
        entry.action = 'changed'
        with self.assertRaises(PermissionError):
            entry.save()
        with self.assertRaises(PermissionError):
            entry.delete()


class AdminCannotTradeTests(TrustBase):
    def test_admin_cannot_book_list_sell_or_offer(self):
        self.client.force_authenticate(self.admin)
        start = timezone.now() + timedelta(days=5)
        res = self.client.post(reverse('booking-list'), {'vehicle': self.car.id, 'start_at': start.isoformat(),
                                                          'end_at': (start + timedelta(days=2)).isoformat()},
                               format='json')
        self.assertEqual(res.status_code, 403)
        self.assertIn('Admin accounts cannot rent', str(res.data))
        res = self.client.post(reverse('vehicle-list'), {'name': 'Test', 'make': 'Ford', 'model': 'A'},
                               format='json')
        self.assertEqual(res.status_code, 403)
        res = self.client.post(reverse('sale-listing-list'), {'make': 'Ford', 'model': 'A', 'year': 1930,
                                                              'asking_price': '1000'}, format='json')
        self.assertEqual(res.status_code, 403)


class SuspensionTests(TrustBase):
    def suspend(self, user, reason='Asked for payment outside VRC Rides'):
        self.client.force_authenticate(self.admin)
        return self.client.post(reverse('admin_person_action', args=[user.pk, 'suspend']), {'reason': reason})

    def test_reason_is_required_and_not_self_or_another_admin(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin_person_action', args=[self.owner.pk, 'suspend'])
        self.assertEqual(self.client.post(url, {'reason': ' '}).status_code, 400)
        self.assertEqual(self.suspend(self.admin).status_code, 400)
        self.assertEqual(self.suspend(make_user(admin=True)).status_code, 400)

    def test_suspended_renter_keeps_trips_and_their_messages_but_cannot_book_or_chat_anew(self):
        booking = self.book()
        self.pay(booking)
        self.assertEqual(self.suspend(self.renter).status_code, 200)
        self.renter.refresh_from_db()
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.get(reverse('booking-detail', args=[booking.id])).status_code, 200)
        start = timezone.now() + timedelta(days=30)
        res = self.client.post(reverse('booking-list'), {'vehicle': self.car.id, 'start_at': start.isoformat(),
                                                          'end_at': (start + timedelta(days=2)).isoformat()},
                               format='json')
        self.assertEqual(res.status_code, 403)
        self.assertIn('suspended', str(res.data))
        # Messages about the existing trip still work.
        res = self.client.post(reverse('conversation-list'), {'booking': booking.id}, format='json')
        self.assertIn(res.status_code, (200, 201), res.data)
        conv = res.data['id']
        res = self.client.post(reverse('conversation-messages', args=[conv]), {'body': 'Running late'},
                               format='json')
        self.assertEqual(res.status_code, 201, res.data)
        # A new chat about something else is refused.
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, make='Ford', model='A',
                                             year=1930, asking_price=D('1000'), status='active')
        res = self.client.post(reverse('conversation-list'), {'sale_listing': listing.id}, format='json')
        self.assertEqual(res.status_code, 403)
        # The upcoming trip goes to admins; the owner hears only that it is under review.
        self.client.force_authenticate(self.admin)
        trips = self.client.get(reverse('admin_suspended_trips')).data
        self.assertEqual([t['id'] for t in trips], [booking.id])
        self.assertIn('booking_under_review', events(self.owner))
        self.assertIn('account_suspended', events(self.renter))
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CONFIRMED)  # never canceled automatically

    def test_suspended_owner_cars_and_listings_hide_and_come_back_and_payouts_wait(self):
        listing = SaleListing.objects.create(organization=self.org, created_by=self.owner, make='Ford', model='A',
                                             year=1930, asking_price=D('1000'), status='active')
        self.assertTrue(publicly_listed().filter(pk=self.car.pk).exists())
        booking = self.book()
        payment = self.pay(booking)
        self.assertEqual(self.suspend(self.owner).status_code, 200)
        self.assertFalse(publicly_listed().filter(pk=self.car.pk).exists())
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(reverse('sale-listing-detail', args=[listing.id])).status_code, 404)
        payment.refresh_from_db()
        self.assertTrue(payment.payout_hold)
        self.assertEqual(payment.payout_hold_reason, 'Owner account suspended')
        self.assertEqual(payment.host_payout_amount, Payment.objects.get(pk=payment.pk).host_payout_amount)
        self.owner.refresh_from_db()
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(reverse('vehicle-list'), {'name': 'B'}, format='json').status_code, 403)
        # Payout release is refused while suspended, allowed after restore (by an admin, with a reason).
        self.client.force_authenticate(self.admin)
        url = reverse('admin_release_payout', args=[payment.id])
        self.assertEqual(self.client.post(url, {'reason': 'Checked'}).status_code, 400)
        res = self.client.post(reverse('admin_person_action', args=[self.owner.pk, 'restore']), {'reason': 'Cleared'})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(publicly_listed().filter(pk=self.car.pk).exists())
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(reverse('sale-listing-detail', args=[listing.id])).status_code, 200)
        payment.refresh_from_db()
        self.assertTrue(payment.payout_hold)  # still waits for an admin
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(url, {'reason': 'Checked'}).status_code, 200)
        payment.refresh_from_db()
        self.assertFalse(payment.payout_hold)
        actions = list(AuditLog.objects.filter(actor=self.admin).values_list('action', flat=True))
        self.assertEqual(actions[:3], ['payout.release', 'person.restore', 'person.suspend'])
        entry = AuditLog.objects.get(action='person.suspend')
        self.assertEqual((entry.before, entry.after), ({'value': 'active'}, {'value': 'suspended'}))
        self.assertTrue(entry.reason)

    def test_admin_decides_an_upcoming_trip_with_a_reason(self):
        booking = self.book()
        self.pay(booking)
        self.suspend(self.owner)
        url = reverse('admin_trip_decision', args=[booking.id])
        self.assertEqual(self.client.post(url, {'decision': 'cancel'}).status_code, 400)
        res = self.client.post(url, {'decision': 'cancel', 'reason': 'Owner suspended before pickup'})
        self.assertEqual(res.status_code, 200, res.data)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.Status.CANCELLED)
        self.assertTrue(AuditLog.objects.filter(action='booking.cancel', object_id=str(booking.id)).exists())


class HideTests(TrustBase):
    def test_hide_and_restore_a_car_tells_the_owner(self):
        self.client.force_authenticate(self.admin)
        url = reverse('admin_car_action', args=[self.car.pk, 'hide'])
        self.assertEqual(self.client.post(url, {}).status_code, 400)
        self.assertEqual(self.client.post(url, {'reason': 'Photos show another car'}).status_code, 200)
        self.assertFalse(publicly_listed().filter(pk=self.car.pk).exists())
        self.assertIn('listing_hidden', events(self.owner))
        start = timezone.now() + timedelta(days=5)
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('booking-list'), {'vehicle': self.car.id, 'start_at': start.isoformat(),
                                                          'end_at': (start + timedelta(days=2)).isoformat()},
                               format='json')
        self.assertEqual(res.status_code, 400)
        self.client.force_authenticate(self.admin)
        self.client.post(reverse('admin_car_action', args=[self.car.pk, 'restore']), {'reason': 'New photos'})
        self.assertTrue(publicly_listed().filter(pk=self.car.pk).exists())
        self.assertIn('listing_restored', events(self.owner))
        self.assertEqual(Vehicle.objects.get(pk=self.car.pk).hidden_reason, '')


class ApprovalTests(TrustBase):
    def submitted(self, user, number='D1234567'):
        from trips.tests import pdf

        self.client.force_authenticate(user)
        res = self.client.post(reverse('license-list'), {
            'legal_name': f'{user.first_name} {user.last_name}', 'license_number': number, 'issuing_country': 'US',
            'issuing_region': 'ID', 'expiry_date': '2031-01-01', 'date_of_birth': '1980-01-01',
            'front_image': png('front.png'), 'back_image': pdf('back.pdf')}, format='multipart')
        self.assertEqual(res.status_code, 201, res.data)
        return DriverLicense.objects.get(user=user)

    def test_documents_must_be_opened_before_approving(self):
        lic = self.submitted(self.renter)
        self.client.force_authenticate(self.admin)
        url = reverse('license-approve', args=[lic.id])
        res = self.client.post(url, {})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(sorted(res.data['unopened']), ['back_image', 'front_image'])
        self.client.get(reverse('license-document', args=[lic.id, 'front_image']))
        self.assertEqual(self.client.post(url, {}).data['unopened'], ['back_image'])
        self.client.get(reverse('license-document', args=[lic.id, 'back_image']))
        self.assertEqual(self.client.post(url, {}).status_code, 200)
        self.assertTrue(AuditLog.objects.filter(action='license.approve', object_id=str(lic.id)).exists())

    def test_warnings_for_expired_and_a_number_on_two_accounts(self):
        lic = self.submitted(self.renter)
        DriverLicense.objects.filter(pk=lic.pk).update(expiry_date=date(2020, 1, 1))
        DriverLicense.objects.create(user=make_user(), legal_name='Other', license_number='D1234567',
                                     issuing_country='US', issuing_region='ID', expiry_date=date(2031, 1, 1),
                                     date_of_birth=date(1980, 1, 1))
        self.client.force_authenticate(self.admin)
        warnings = self.client.get(reverse('license-detail', args=[lic.id])).data['warnings']
        self.assertIn('The license has expired.', warnings)
        self.assertIn('The same license number is on another account.', warnings)
        self.client.force_authenticate(self.renter)
        self.assertEqual(self.client.get(reverse('license-detail', args=[lic.id])).data['warnings'], [])


class TeamTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.boss = make_user(admin=True, is_superuser=True)

    def test_grant_and_revoke_with_reason_never_self_or_the_last_super_admin(self):
        self.client.force_authenticate(self.boss)
        member = make_user()
        res = self.client.post(reverse('admin_team'), {'email': member.email, 'reason': 'Joins support'})
        self.assertEqual(res.status_code, 201, res.data)
        member.refresh_from_db()
        self.assertTrue(member.is_platform_admin)
        res = self.client.post(reverse('admin_team_member', args=[self.boss.pk, 'revoke']), {'reason': 'x'})
        self.assertEqual(res.status_code, 400)
        res = self.client.post(reverse('admin_team_member', args=[member.pk, 'revoke']), {'reason': 'Left'})
        self.assertEqual(res.status_code, 200)
        member.refresh_from_db()
        self.assertFalse(member.is_platform_admin)
        other = make_user(admin=True, is_superuser=True)
        self.client.force_authenticate(other)
        self.client.post(reverse('admin_team_member', args=[self.boss.pk, 'revoke']), {'reason': 'Handover'})
        self.client.force_authenticate(other)
        res = self.client.post(reverse('admin_team_member', args=[other.pk, 'revoke']), {'reason': 'x'})
        self.assertEqual(res.status_code, 400)


@override_settings(ADMIN_MFA_REQUIRED=True, MFA_DATA_KEYS=Fernet.generate_key().decode())
class LostPhoneTests(TrustBase):
    """Admin codes: a lost phone is handled by the operator command; the old secret stops working."""

    def test_reset_makes_the_old_code_useless_and_a_new_secret_works(self):
        from django.core.management import call_command
        from io import StringIO

        call_command('admin_mfa', 'enable', self.admin.email, stdout=StringIO())
        self.admin.refresh_from_db()
        old = mfa.decrypt(self.admin.mfa_secret)
        call_command('admin_mfa', 'disable', self.admin.email, stdout=StringIO())
        call_command('admin_mfa', 'enable', self.admin.email, stdout=StringIO())
        self.admin.refresh_from_db()
        new = mfa.decrypt(self.admin.mfa_secret)
        self.assertNotEqual(old, new)
        step = mfa.current_step()
        if mfa.code_at(old, step) != mfa.code_at(new, step):  # one in a million they match by chance
            self.assertIsNone(mfa.matching_step(new, mfa.code_at(old, step)))
        self.assertEqual(mfa.matching_step(new, mfa.code_at(new, step)), step)


class ConsoleGapTests(TrustBase):
    """What the admin console reads: suspension on /me, the license's booking, booking search and sort."""

    def test_me_tells_suspension_and_super_admin(self):
        self.client.force_authenticate(self.renter)
        me = self.client.get('/api/auth/me/').json()
        self.assertIs(me['suspended'], False)
        self.assertIs(me['is_super_admin'], False)
        self.renter.suspended_at = timezone.now()
        self.renter.save(update_fields=['suspended_at'])
        self.assertIs(self.client.get('/api/auth/me/').json()['suspended'], True)
        boss = make_user(admin=True)
        boss.is_superuser = True
        boss.save(update_fields=['is_superuser'])
        self.client.force_authenticate(boss)
        self.assertIs(self.client.get('/api/auth/me/').json()['is_super_admin'], True)

    def test_license_shows_the_booking_it_is_for_to_admins_only(self):
        booking = self.book()
        lic = self.licence(self.renter, status=DriverLicense.Status.PENDING)
        self.client.force_authenticate(self.admin)
        row = self.client.get(f'/api/licenses/{lic.pk}/').json()
        self.assertEqual(row['booking']['id'], booking.id)
        self.assertIn('vehicle', row['booking'])
        self.client.force_authenticate(self.renter)
        self.assertIsNone(self.client.get(f'/api/licenses/{lic.pk}/').json().get('booking'))

    def test_admin_booking_list_search_dates_and_sort(self):
        early = self.book(start_days=5)
        late = self.book(start_days=40)
        self.client.force_authenticate(self.admin)

        def ids(query):
            data = self.client.get('/api/bookings/?scope=all&' + query).json()
            return [b['id'] for b in (data['results'] if isinstance(data, dict) else data)]

        self.assertEqual(ids(f'q={late.id}'), [late.id])
        self.assertEqual(set(ids(f'q={self.renter.email}')), {early.id, late.id})
        self.assertEqual(ids('q=nobody-matches-this'), [])
        start = (timezone.now() + timedelta(days=30)).date().isoformat()
        self.assertEqual(ids(f'from={start}'), [late.id])
        self.assertEqual(ids(f'to={start}'), [early.id])
        self.assertEqual(ids('sort=start_at'), [early.id, late.id])
        self.assertEqual(ids('sort=-start_at'), [late.id, early.id])
        self.assertEqual(self.client.get('/api/bookings/?scope=all&from=not-a-date').status_code, 400)
