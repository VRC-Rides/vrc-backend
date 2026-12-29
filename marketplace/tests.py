"""Phase 4: buy and sell (lead-gen only), favorites and saved searches."""

import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from assets.models import Vehicle
from bookings.models import BlockedDate, Booking
from bookings.services import BookingError, cancel_booking, create_booking
from notifications.models import NotificationTask
from payments.services import create_booking_payment, mark_payment_succeeded
from vrcrides.testing import StripeMixin, days_from_now, make_org, make_user, owner_with_car

from .models import Offer, SaleDocument, SaleListing, SaleListingImage, SavedSearch
from .services import MarketplaceError, accept_offer, make_offer
from .tasks import expire_offers, send_saved_search_alerts

D = Decimal


def rows(data):
    return data['results'] if isinstance(data, dict) else data


class MarketBase(StripeMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self._media = tempfile.mkdtemp(prefix='vrc-private-')
        override = override_settings(PRIVATE_MEDIA_ROOT=self._media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self._media, True)
        self.seller, self.org, self.car = owner_with_car(year=1977, make='Pontiac', model='Firebird')
        self.buyer = make_user()
        self.other_buyer = make_user()
        self.admin = make_user(admin=True)

    def listing(self, *, vehicle=None, price='38000', publish=True, negotiable=True, **kw):
        listing = SaleListing.objects.create(
            organization=self.org, created_by=self.seller, vehicle=vehicle, year=kw.pop('year', 1977),
            make=kw.pop('make', 'Pontiac'), model=kw.pop('model', 'Firebird'), asking_price=D(price),
            negotiable=negotiable, vin='1G2FS87K7LN123456', country=kw.pop('country', 'US'), state='ID',
            city='Boise', **kw,
        )
        SaleListingImage.objects.create(listing=listing, image=f'sale-listings/{listing.id}/a.jpg', position=1)
        if publish:
            self.client.force_authenticate(self.seller)
            res = self.client.post(reverse('sale-listing-publish', args=[listing.id]))
            assert res.status_code == 200, res.data
            listing.refresh_from_db()
        return listing

    def offer(self, listing, user, amount):
        self.client.force_authenticate(user)
        return self.client.post(reverse('sale-listing-offers', args=[listing.id]), {'amount': amount})


class ListingTests(MarketBase):
    def test_create_draft_and_publish_gate(self):
        newbie = make_user()
        make_org(newbie, approved=False)
        self.client.force_authenticate(newbie)
        res = self.client.post(reverse('sale-listing-list'), {
            'year': 1977, 'make': 'Ford', 'model': 'Bronco', 'asking_price': '45000', 'country': 'CA',
            'state': 'Ontario', 'city': 'Toronto', 'vin': 'abc123xyz9',
        }, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['status'], 'draft')
        self.assertEqual(res.data['currency'], 'CAD')
        self.assertEqual(res.data['era'], 'classic')
        self.assertEqual(res.data['state'], 'ON')
        self.assertEqual(res.data['distance_unit'], 'km')
        listing_id = res.data['id']
        res = self.client.post(reverse('sale-listing-publish', args=[listing_id]))
        self.assertEqual(res.status_code, 400)
        self.assertIn('approved', str(res.data))
        self.assertIn('photo', str(res.data))
        # Not visible publicly while a draft.
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(reverse('sale-listing-detail', args=[listing_id])).status_code, 404)

    def test_public_view_masks_vin_and_hides_contacts_and_docs(self):
        listing = self.listing()
        SaleDocument.objects.create(listing=listing, kind='title',
                                    file=SimpleUploadedFile('t.pdf', b'%PDF', content_type='application/pdf'))
        self.client.force_authenticate(None)
        res = self.client.get(reverse('sale-listing-detail', args=[listing.id]))
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('vin', res.data)
        self.assertEqual(res.data['vin_masked'][-4:], '3456')
        self.assertNotIn(self.seller.email, str(res.data))
        self.assertIn('complete the sale themselves', res.data['sale_note'])
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.get(reverse('sale-listing-documents', args=[listing.id])).status_code, 403)
        doc = listing.documents.first()
        self.assertEqual(self.client.get(reverse('sale-listing-document-file', args=[listing.id, doc.id])).status_code, 404)
        # Seller sees the full VIN.
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.get(reverse('sale-listing-detail', args=[listing.id])).data['vin'],
                         '1G2FS87K7LN123456')

    def test_search_filters(self):
        self.listing(price='38000')
        self.listing(make='Ford', model='Mustang', year=1965, price='52000', country='CA')
        self.client.force_authenticate(None)
        data = rows(self.client.get(reverse('sale-listing-list'), {'make': 'ford'}).data)
        self.assertEqual([r['make'] for r in data], ['Ford'])
        self.assertEqual(data[0]['currency'], 'CAD')
        data = rows(self.client.get(reverse('sale-listing-list'), {'price_max': '40000'}).data)
        self.assertEqual(len(data), 1)
        data = rows(self.client.get(reverse('sale-listing-list'), {'era': 'classic', 'sort': '-price'}).data)
        self.assertEqual([r['asking_price'] for r in data], ['52000.00', '38000.00'])

    def test_foreign_user_cannot_edit_or_link_others_car(self):
        listing = self.listing()
        self.client.force_authenticate(self.buyer)
        res = self.client.patch(reverse('sale-listing-detail', args=[listing.id]), {'asking_price': '1'}, format='json')
        self.assertEqual(res.status_code, 404)
        res = self.client.post(reverse('sale-listing-list'), {
            'year': 1977, 'make': 'X', 'model': 'Y', 'asking_price': '1', 'vehicle': self.car.id}, format='json')
        self.assertEqual(res.status_code, 400)


class OfferTests(MarketBase):
    def test_offer_uses_the_listing_title(self):
        listing = self.listing(trim='Trans Am', title='1977 Pontiac Firebird Trans Am')
        res = self.offer(listing, self.buyer, '30000')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['listing_title'], '1977 Pontiac Firebird Trans Am')

    def test_counter_offer_accept_shares_contacts_and_closes_others(self):
        listing = self.listing(price='38000')
        res = self.offer(listing, self.buyer, '30000')
        self.assertEqual(res.status_code, 201, res.data)
        first = res.data['id']
        self.assertIsNone(res.data['contacts'])
        self.assertEqual(self.offer(listing, self.other_buyer, '31000').status_code, 201)
        # Buyer cannot answer their own offer.
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(reverse('offer-accept', args=[first])).status_code, 400)

        self.client.force_authenticate(self.seller)
        res = self.client.post(reverse('offer-counter', args=[first]), {'amount': '34000', 'message': 'Meet me?'})
        self.assertEqual(res.status_code, 200, res.data)
        counter_id = res.data['id']
        self.assertEqual(res.data['made_by'], 'seller')
        self.assertEqual(Offer.objects.get(pk=first).status, 'countered')
        # Seller cannot accept their own counter.
        self.assertEqual(self.client.post(reverse('offer-accept', args=[counter_id])).status_code, 400)

        self.client.force_authenticate(self.buyer)
        res = self.client.post(reverse('offer-accept', args=[counter_id]))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'accepted')
        self.assertEqual(res.data['contacts']['seller']['email'], self.seller.email)
        listing.refresh_from_db()
        self.assertEqual(listing.status, 'under_offer')
        self.assertEqual(Offer.objects.get(listing=listing, buyer=self.other_buyer).status, 'declined')
        # New offers are refused while under offer; documents open to the accepted buyer only.
        self.assertEqual(self.offer(listing, make_user(), '40000').status_code, 400)
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.get(reverse('sale-listing-documents', args=[listing.id])).status_code, 200)
        self.client.force_authenticate(self.other_buyer)
        self.assertEqual(self.client.get(reverse('sale-listing-documents', args=[listing.id])).status_code, 403)
        res = self.client.get(reverse('offer-list'))
        self.assertTrue(all(o['contacts'] is None for o in rows(res.data)))
        # Seller sees the buyer's contacts.
        self.client.force_authenticate(self.seller)
        res = self.client.get(reverse('offer-detail', args=[counter_id]))
        self.assertEqual(res.data['contacts']['buyer']['email'], self.buyer.email)

    def test_cannot_offer_on_own_listing(self):
        listing = self.listing()
        res = self.offer(listing, self.seller, '30000')
        self.assertEqual(res.status_code, 400)
        self.assertIn('own listing', str(res.data))

    def test_only_one_accepted_offer_even_if_status_check_is_bypassed(self):
        listing = self.listing()
        a = make_offer(listing, self.buyer, D('30000'))
        b = make_offer(listing, self.other_buyer, D('31000'))
        accept_offer(a, self.seller)
        # Simulate a racing worker that read the listing as active before the first accept committed.
        SaleListing.objects.filter(pk=listing.pk).update(status='active')
        Offer.objects.filter(pk=b.pk).update(status='pending')
        with self.assertRaisesMessage(MarketplaceError, 'already accepted'):
            accept_offer(b, self.seller)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Offer.objects.filter(pk=b.pk).update(status='accepted')

    def test_withdraw_decline_fixed_price_and_one_open_offer(self):
        listing = self.listing(negotiable=False, price='20000')
        self.assertEqual(self.offer(listing, self.buyer, '15000').status_code, 400)
        res = self.offer(listing, self.buyer, '20000')
        self.assertEqual(res.status_code, 201)
        self.assertEqual(self.offer(listing, self.buyer, '20000').status_code, 400)  # already open
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.post(reverse('offer-withdraw', args=[res.data['id']])).status_code, 400)
        self.assertEqual(self.client.post(reverse('offer-counter', args=[res.data['id']]),
                                          {'amount': '25000'}).status_code, 400)  # fixed price
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(reverse('offer-withdraw', args=[res.data['id']])).status_code, 200)
        res = self.offer(listing, self.buyer, '20000')
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.post(reverse('offer-decline', args=[res.data['id']])).data['status'], 'declined')
        self.client.force_authenticate(self.other_buyer)
        self.assertEqual(self.client.get(reverse('offer-detail', args=[res.data['id']])).status_code, 404)

    def test_offers_expire(self):
        listing = self.listing()
        offer = make_offer(listing, self.buyer, D('30000'))
        Offer.objects.filter(pk=offer.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(expire_offers(), 1)
        self.assertEqual(Offer.objects.get(pk=offer.pk).status, 'expired')
        # An expired offer cannot be accepted even before the sweep runs.
        offer2 = make_offer(listing, self.other_buyer, D('30000'))
        Offer.objects.filter(pk=offer2.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        with self.assertRaisesMessage(MarketplaceError, 'expired'):
            accept_offer(offer2, self.seller)

    def test_reopen_after_deal_falls_through(self):
        listing = self.listing()
        offer = make_offer(listing, self.buyer, D('30000'))
        accept_offer(offer, self.seller)
        self.client.force_authenticate(self.seller)
        res = self.client.post(reverse('sale-listing-reopen', args=[listing.id]))
        self.assertEqual(res.status_code, 400)  # the buyer must be told why
        res = self.client.post(reverse('sale-listing-reopen', args=[listing.id]),
                               {'reason': 'The buyer stopped answering'})
        self.assertEqual(res.data['status'], 'active')
        offer = Offer.objects.get(pk=offer.pk)
        self.assertEqual((offer.status, offer.closed_reason), ('cancelled', 'The buyer stopped answering'))
        self.client.force_authenticate(self.buyer)
        mine = self.client.get(reverse('offer-detail', args=[offer.id])).data
        self.assertEqual(mine['closed_reason'], 'The buyer stopped answering')
        self.assertEqual(mine['asking_price'], str(listing.asking_price))


class HiddenListingOfferTests(MarketBase):
    """Review, Dec 2026: a buyer with an earlier offer could still offer on a hidden listing or a suspended seller."""

    def test_no_new_offer_on_a_hidden_listing_or_from_a_suspended_seller(self):
        from django.utils import timezone

        listing = self.listing(price='30000')
        first = make_offer(listing, self.buyer, D('25000'))
        type(first).objects.filter(pk=first.pk).update(status='withdrawn')  # free to offer again
        make_offer(SaleListing.objects.get(pk=listing.pk), self.other_buyer, D('25500'))
        SaleListing.objects.filter(pk=listing.pk).update(hidden_at=timezone.now(), hidden_reason='Check')
        with self.assertRaises(MarketplaceError):
            make_offer(SaleListing.objects.get(pk=listing.pk), self.buyer, D('26000'))
        SaleListing.objects.filter(pk=listing.pk).update(hidden_at=None)
        type(self.seller).objects.filter(pk=self.seller.pk).update(suspended_at=timezone.now())
        with self.assertRaises(MarketplaceError):
            make_offer(SaleListing.objects.get(pk=listing.pk), self.buyer, D('26000'))


class RentAndSellTests(MarketBase):
    def book(self, user=None):
        start = days_from_now(10)
        return create_booking(user=user or self.buyer, vehicle=self.car, start_at=start,
                              end_at=start + timedelta(days=2))

    def test_under_offer_blocks_new_rentals(self):
        listing = self.listing(vehicle=self.car)
        self.book()  # still rentable while merely listed for sale
        offer = make_offer(listing, self.other_buyer, D('30000'))
        accept_offer(offer, self.seller)
        with self.assertRaises(BookingError):
            self.book(user=make_user())
        self.client.force_authenticate(None)
        ids = [v['id'] for v in rows(self.client.get(reverse('vehicle-list')).data)]
        self.assertNotIn(self.car.id, ids)

    def test_mark_sold_blocked_by_future_confirmed_booking(self):
        booking = self.book()
        payment = create_booking_payment(booking=booking, customer=self.buyer)
        self.stripe.set_status(payment.transaction_id, 'succeeded')
        mark_payment_succeeded(payment=payment, transaction_id=payment.transaction_id)
        listing = self.listing(vehicle=self.car)
        self.client.force_authenticate(self.seller)
        res = self.client.post(reverse('sale-listing-mark-sold', args=[listing.id]))
        self.assertEqual(res.status_code, 400)
        self.assertIn('upcoming rental', str(res.data))
        booking.refresh_from_db()
        cancel_booking(booking, user=self.seller, reason='Selling the car')
        res = self.client.post(reverse('sale-listing-mark-sold', args=[listing.id]))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'sold')
        self.car.refresh_from_db()
        self.assertFalse(self.car.is_active)
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, 'cancelled')

    def test_one_open_listing_per_car(self):
        self.listing(vehicle=self.car)
        second = self.listing(vehicle=None, publish=False)
        second.vehicle = self.car
        with self.assertRaises(IntegrityError), transaction.atomic():
            second.save()


class FavoritesAndSavedSearchTests(MarketBase):
    def test_favorites_are_private_and_idempotent(self):
        listing = self.listing()
        self.client.force_authenticate(self.buyer)
        self.assertEqual(self.client.post(reverse('favorite-list'), {'sale_listing': listing.id}).status_code, 201)
        self.assertEqual(self.client.post(reverse('favorite-list'), {'sale_listing': listing.id}).status_code, 200)
        self.assertEqual(self.client.post(reverse('favorite-list'), {'vehicle': self.car.id}).status_code, 201)
        self.assertEqual(self.client.post(reverse('favorite-list'), {}).status_code, 400)
        self.assertEqual(len(rows(self.client.get(reverse('favorite-list')).data)), 2)
        self.client.force_authenticate(self.other_buyer)
        self.assertEqual(len(rows(self.client.get(reverse('favorite-list')).data)), 0)

    def test_saved_search_alerts_new_matches_once(self):
        self.client.force_authenticate(self.buyer)
        res = self.client.post(reverse('saved-search-list'), {
            'kind': 'buy', 'name': '70s Pontiacs', 'params': {'make': 'Pontiac', 'year_max': 1979}}, format='json')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.client.post(reverse('saved-search-list'), {
            'kind': 'buy', 'params': {'evil': 'x'}}, format='json').status_code, 400)
        SavedSearch.objects.filter(pk=res.data['id']).update(created_at=timezone.now() - timedelta(hours=1))
        self.listing()
        self.listing(make='Ford', model='Mustang')  # no match
        before = NotificationTask.objects.filter(user=self.buyer, payload__event='saved_search_match').count()
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(send_saved_search_alerts(), 1)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(send_saved_search_alerts(), 0)  # nothing new since last alert
        after = NotificationTask.objects.filter(user=self.buyer, payload__event='saved_search_match').count()
        self.assertEqual(after - before, 1)


class SavedSearchDistanceAndDatesTests(MarketBase):
    URL = 'saved-search-list'

    def save(self, params, **extra):
        self.client.force_authenticate(self.buyer)
        return self.client.post(reverse(self.URL), {'kind': 'rent', 'name': 'Trip', 'params': params, **extra}, format='json')

    def run_alerts(self):
        # The test car has no Stripe payouts, so treat every car as listed.
        with patch('assets.listing.publicly_listed', side_effect=lambda qs=None: qs), \
                self.captureOnCommitCallbacks(execute=True):
            return send_saved_search_alerts()

    def backdate(self, pk):
        SavedSearch.objects.filter(pk=pk).update(created_at=timezone.now() - timedelta(hours=1))

    def test_distance_and_dates_are_kept(self):
        params = {'near': 'Boise', 'radius_km': 80, 'lat': '43.6', 'lng': '-116.2',
                  'start_date': '2099-06-01', 'end_date': '2099-06-05'}
        res = self.save(params)
        self.assertEqual(res.status_code, 201, res.data)
        for key, value in params.items():
            self.assertEqual(res.data['params'][key], str(value))
        self.assertFalse(res.data['dates_passed'])

    def test_dates_passed_flag(self):
        res = self.save({'start_date': '2020-06-01', 'end_date': '2020-06-05'})
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(res.data['dates_passed'])

    def test_alert_only_counts_cars_free_on_the_dates(self):
        start, end = timezone.localdate() + timedelta(days=30), timezone.localdate() + timedelta(days=33)
        res = self.save({'start_date': start.isoformat(), 'end_date': end.isoformat()})
        self.backdate(res.data['id'])
        Vehicle.objects.filter(pk=self.car.pk).update(created_at=timezone.now())
        BlockedDate.objects.create(vehicle=self.car, start_date=start, end_date=start)
        self.assertEqual(self.run_alerts(), 0)  # the only car is blocked on those dates
        BlockedDate.objects.all().delete()
        SavedSearch.objects.filter(pk=res.data['id']).update(last_alerted_at=None)
        self.assertEqual(self.run_alerts(), 1)

    def test_alert_only_counts_cars_within_the_radius(self):
        Vehicle.objects.filter(pk=self.car.pk).update(approx_latitude='43.615', approx_longitude='-116.202')
        far = self.save({'lat': '47.6', 'lng': '-122.3', 'radius_km': 50})
        near = self.save({'lat': '43.6', 'lng': '-116.2', 'radius_km': 50})
        self.backdate(far.data['id'])
        self.backdate(near.data['id'])
        self.assertEqual(self.run_alerts(), 1)
        self.assertEqual(NotificationTask.objects.filter(user=self.buyer, payload__event='saved_search_match').count(), 1)

    def test_no_alerts_when_dates_have_passed(self):
        res = self.save({'start_date': '2020-06-01', 'end_date': '2020-06-05'})
        self.backdate(res.data['id'])
        self.assertEqual(self.run_alerts(), 0)

    def test_unknown_place_does_not_break_the_run(self):
        res = self.save({'near': 'Nowhereville'})
        self.backdate(res.data['id'])
        self.assertEqual(self.run_alerts(), 0)


class OfferThrottleTests(MarketBase):
    def test_offer_creation_is_rate_limited(self):
        from rest_framework.throttling import ScopedRateThrottle

        listing = self.listing()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'offers': '2/hour'}):
            self.client.force_authenticate(self.buyer)
            codes = []
            for amount in ('1000', '1000', '1000'):
                res = self.client.post(reverse('sale-listing-offers', args=[listing.id]), {'amount': amount})
                codes.append(res.status_code)
                if res.status_code == 201:
                    self.client.post(reverse('offer-withdraw', args=[res.data['id']]))
        self.assertEqual(codes[-1], 429)
