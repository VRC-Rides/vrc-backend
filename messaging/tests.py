"""Phase 4: messaging, blocks and reports."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APITestCase

from bookings.services import create_booking
from marketplace.models import SaleListing, SaleListingImage
from notifications.models import NotificationTask
from vrcrides.testing import days_from_now, make_user, owner_with_car

from .models import Conversation, Report


def rows(data):
    return data['results'] if isinstance(data, dict) else data


class MessagingTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.org, self.car = owner_with_car()
        self.renter = make_user()
        self.stranger = make_user()
        self.admin = make_user(admin=True)
        start = days_from_now(5)
        self.booking = create_booking(user=self.renter, vehicle=self.car, start_at=start,
                                      end_at=start + timedelta(days=2))

    def start(self, user, **payload):
        self.client.force_authenticate(user)
        return self.client.post(reverse('conversation-list'), payload, format='json')

    def test_booking_conversation_is_single_and_private(self):
        res = self.start(self.renter, booking=self.booking.id, body='Hi, is the car manual?')
        self.assertEqual(res.status_code, 201, res.data)
        conv_id = res.data['id']
        res = self.start(self.owner, booking=self.booking.id)
        self.assertEqual(res.data['id'], conv_id)  # reused, not duplicated
        self.assertEqual(Conversation.objects.filter(booking=self.booking).count(), 1)
        self.assertEqual(res.data['unread_count'], 1)
        self.assertNotIn(self.renter.email, str(res.data))

        self.assertEqual(self.start(self.stranger, booking=self.booking.id).status_code, 400)
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(reverse('conversation-messages', args=[conv_id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('conversation-messages', args=[conv_id]),
                                          {'body': 'hey'}).status_code, 404)

        self.client.force_authenticate(self.owner)
        res = self.client.get(reverse('conversation-messages', args=[conv_id]))
        self.assertEqual(len(res.data), 1)
        self.assertFalse(res.data[0]['is_mine'])
        res = self.client.get(reverse('conversation-detail', args=[conv_id]))
        self.assertEqual(res.data['unread_count'], 0)

    def test_the_list_says_whether_the_last_message_is_mine(self):
        conv = self.start(self.renter, booking=self.booking.id, body='Hi, is the car manual?').data['id']
        res = self.client.get(reverse('conversation-detail', args=[conv]))
        self.assertTrue(res.data['last_message_mine'])
        self.client.force_authenticate(self.owner)
        self.assertFalse(self.client.get(reverse('conversation-detail', args=[conv])).data['last_message_mine'])

    def test_email_once_per_unread_streak(self):
        res = self.start(self.renter, booking=self.booking.id)
        conv = res.data['id']
        with self.captureOnCommitCallbacks(execute=True):
            for text in ('one', 'two', 'three'):
                self.client.post(reverse('conversation-messages', args=[conv]), {'body': text})
        emails = NotificationTask.objects.filter(user=self.owner, payload__event='new_message').count()
        self.assertEqual(emails, 1)

    def test_listing_conversation_and_block(self):
        listing = SaleListing.objects.create(organization=self.org, year=1977, make='Pontiac', model='Firebird',
                                             asking_price=Decimal('30000'), status='active')
        SaleListingImage.objects.create(listing=listing, image='x.jpg')
        res = self.start(self.stranger, sale_listing=listing.id, body='Still available?')
        self.assertEqual(res.status_code, 201, res.data)
        conv = res.data['id']
        self.assertEqual(self.start(self.owner, sale_listing=listing.id).status_code, 400)  # seller replies in inbox

        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(reverse('conversation-block', args=[conv])).status_code, 200)
        self.client.force_authenticate(self.stranger)
        res = self.client.post(reverse('conversation-messages', args=[conv]), {'body': 'hello?'})
        self.assertEqual(res.status_code, 400)
        self.client.force_authenticate(self.owner)
        self.client.post(reverse('conversation-unblock', args=[conv]))
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.post(reverse('conversation-messages', args=[conv]),
                                          {'body': 'hello?'}).status_code, 201)

    def test_messages_are_rate_limited(self):
        from rest_framework.throttling import ScopedRateThrottle

        conv = self.start(self.renter, booking=self.booking.id).data['id']
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'messages': '3/min'}):
            cache.clear()
            codes = [self.client.post(reverse('conversation-messages', args=[conv]), {'body': f'm{i}'}).status_code
                     for i in range(4)]
        self.assertEqual(codes, [201, 201, 201, 429])

    def test_report_and_admin_resolve(self):
        self.client.force_authenticate(self.renter)
        res = self.client.post(reverse('report-list'), {'kind': 'vehicle', 'object_id': self.car.id,
                                                        'reason': 'off_platform', 'details': 'Asked for cash'})
        self.assertEqual(res.status_code, 201, res.data)
        report_id = res.data['id']
        self.assertEqual(self.client.post(reverse('report-resolve', args=[report_id])).status_code, 403)
        self.client.force_authenticate(self.stranger)
        self.assertEqual(len(rows(self.client.get(reverse('report-list')).data)), 0)
        self.client.force_authenticate(self.admin)
        self.assertEqual(len(rows(self.client.get(reverse('report-list'), {'status': 'open'}).data)), 1)
        res = self.client.post(reverse('report-resolve', args=[report_id]), {'status': 'resolved', 'note': 'Warned'})
        self.assertEqual(res.data['status'], 'resolved')
        self.assertEqual(Report.objects.get(pk=report_id).resolved_by, self.admin)


class SubjectNameTests(APITestCase):
    def test_sale_conversation_uses_the_listing_title(self):
        owner, org, _ = owner_with_car()
        listing = SaleListing.objects.create(organization=org, year=1979, make='Mercury', model='Cougar',
                                             trim='XR-7', title='1979 Mercury Cougar XR-7',
                                             asking_price=Decimal('18000'), status='active')
        SaleListingImage.objects.create(listing=listing, image='x.jpg')
        buyer = make_user()
        self.client.force_authenticate(buyer)
        res = self.client.post(reverse('conversation-list'), {'sale_listing': listing.id, 'body': 'Hi'},
                               format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['subject']['title'], '1979 Mercury Cougar XR-7')
