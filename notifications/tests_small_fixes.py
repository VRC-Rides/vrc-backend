"""Small fixes round: each email shows only what it is about, and the samples about one claim agree."""

import re
from unittest import mock

from django.test import TestCase

from assets.models import VehicleImage
from bookings.services import create_booking
from marketplace.tests import MarketBase
from notifications.compose import compose_parts
from notifications.models import NotificationTask
from notifications.samples import build_samples
from vrcrides.testing import days_from_now, make_user, owner_with_car

# Test photos have no files: give each stored photo a plain address so the email shows which car it carries.
def _photo(field, size='large'):
    return f'https://img.test/{field.name}' if field else ''


PHOTO = mock.patch('notifications.facts.image_url', _photo)
MONEY = r'\$[0-9,]+(?:\.[0-9]{2})?'


def sent_parts(user, event):
    task = NotificationTask.objects.filter(user=user, channel='email', payload__event=event).latest('id')
    return compose_parts(event, task.payload['context'], user=user)


@PHOTO
class RealEmailTests(MarketBase):
    def test_hidden_and_shown_again_show_that_car_and_no_trip(self):
        from adminops.console import _set_hidden

        mustang = self.car
        mustang.name = '1965 Ford Mustang Convertible'
        mustang.save(update_fields=['name'])
        VehicleImage.objects.create(vehicle=mustang, image=f'vehicles/{mustang.id}/mustang.jpg', position=1)
        renter = make_user()
        create_booking(user=renter, vehicle=mustang, start_at=days_from_now(5), end_at=days_from_now(7))
        for hide, event in ((True, 'listing_hidden'), (False, 'listing_restored')):
            _set_hidden(admin=self.admin, obj=mustang, hide=hide, reason='Photos to check' if hide else '', kind='car')
            parts = sent_parts(self.seller, event)
            self.assertIn(f'vehicles/{mustang.id}/', parts['html'], event)
            self.assertIn('1965 Ford Mustang Convertible', parts['html'], event)
            for word in ('Pickup', 'Return', 'Time zone', 'Booking '):
                self.assertNotIn(word, parts['text'], f'{event}: {word}')

    def test_account_suspended_and_active_again_show_no_car(self):
        from adminops.console import restore_person, suspend_person

        create_booking(user=self.buyer, vehicle=self.car, start_at=days_from_now(5), end_at=days_from_now(7))
        suspend_person(admin=self.admin, user=self.buyer, reason='Reports of payment outside VRC Rides.')
        restore_person(admin=self.admin, user=self.buyer, reason='Checked.')
        for event in ('account_suspended', 'account_restored'):
            parts = sent_parts(self.buyer, event)
            self.assertNotIn(self.car.name, parts['text'], event)
            self.assertNotIn('Pickup', parts['text'], event)

    def test_new_offer_and_buyer_counter_tell_the_seller_the_deadline_in_the_cars_time(self):
        from marketplace.models import Offer
        from marketplace.services import counter_offer

        listing = self.listing()
        self.assertEqual(self.offer(listing, self.buyer, '33000').status_code, 201)
        received = sent_parts(self.seller, 'offer_received')['text']
        self.assertRegex(received, r'counter it by [A-Z][a-z]{2} \d+, \d{4}, \d+:\d\d [AP]M, Mountain time')
        first = Offer.objects.get(listing=listing, made_by='buyer')
        seller_counter = counter_offer(first, self.seller, amount=36000)
        counter_offer(seller_counter, self.buyer, amount=34500)
        countered = sent_parts(self.seller, 'offer_countered')['text']
        self.assertIn('answered your counter-offer', countered)
        self.assertRegex(countered, r'counter it by [A-Z][a-z]{2} \d+, \d{4}, \d+:\d\d [AP]M, Mountain time')


class SampleTests(TestCase):
    def setUp(self):
        photo = mock.patch('notifications.facts.image_url', _photo)
        photo.start()
        self.addCleanup(photo.stop)
        owner, _org, self.car = owner_with_car(daily_rate='285.00', deposit='500')
        owner.email = 'owner-small@example.com'
        owner.save(update_fields=['email'])
        self.car.name = '1966 Oldsmobile Toronado'
        self.car.save(update_fields=['name'])
        VehicleImage.objects.create(vehicle=self.car, image=f'vehicles/{self.car.id}/toronado.jpg')
        _o, _g, self.mustang = owner_with_car(daily_rate='250.00')
        self.mustang.organization = self.car.organization
        self.mustang.name = '1965 Ford Mustang Convertible'
        self.mustang.save(update_fields=['organization', 'name'])
        VehicleImage.objects.create(vehicle=self.mustang, image=f'vehicles/{self.mustang.id}/mustang.jpg')
        renter = make_user('renter-small@example.com')
        create_booking(user=renter, vehicle=self.car, start_at=days_from_now(4), end_at=days_from_now(6))
        self.samples = {(s['audience'], s['event'], s['number']): s for s in build_samples()}

    def find(self, event, audience=None):
        return [s for (a, e, _n), s in self.samples.items() if e == event and (audience is None or a == audience)]

    def test_hidden_and_shown_again_samples_show_the_mustang_and_no_trip(self):
        for event in ('listing_hidden', 'listing_restored'):
            (sample,) = self.find(event)
            self.assertIn('1965 Ford Mustang Convertible', sample['subject'])
            self.assertIn(f'vehicles/{self.mustang.id}/', sample['html'], event)
            self.assertNotIn(f'vehicles/{self.car.id}/', sample['html'], event)
            self.assertNotIn('toronado', sample['html'].lower(), event)
            for word in ('Pickup', 'Return', 'Time zone'):
                self.assertNotIn(word, sample['text'], f'{event}: {word}')

    def test_account_suspended_and_active_again_samples_show_no_car(self):
        for event in ('account_suspended', 'account_restored'):
            (sample,) = self.find(event)
            self.assertNotIn('Toronado', sample['text'], event)
            self.assertNotIn('toronado', sample['html'], event)
            self.assertNotIn('Pickup', sample['text'], event)

    def test_every_sample_about_the_damage_claim_uses_one_amount(self):
        events = ('damage_claim_opened', 'damage_claim_reminder', 'damage_claim_decided_renter',
                  'damage_claim_answered', 'damage_claim_decided_owner', 'claim_money_sent')
        seen = {}
        for event in events:
            for sample in self.find(event):
                seen[event] = set(re.findall(MONEY, sample['text'])) - {''}
        alerts = [s for s in self.find('admin_alert') if 'Damage claim' in s['subject']]
        self.assertEqual(len(alerts), 1)
        body = alerts[0]['text'].split('Booking ')[0]
        seen['admin_alert'] = set(re.findall(MONEY, body))
        for event, amounts in seen.items():
            self.assertEqual(amounts, {'$500'}, f'{event}: {amounts}')


@PHOTO
class OfferSampleTests(MarketBase):
    def test_offer_samples_tell_the_seller_when_to_answer_even_from_a_closed_offer(self):
        from marketplace.models import Offer
        from marketplace.services import counter_offer

        for person, address in ((self.seller, 'seller-offer@example.com'), (self.buyer, 'buyer-offer@example.com')):
            person.email = address
            person.save(update_fields=['email'])
        listing = self.listing()
        self.assertEqual(self.offer(listing, self.buyer, '33000').status_code, 201)
        first = Offer.objects.get(listing=listing, made_by='buyer')
        counter_offer(counter_offer(first, self.seller, amount=36000), self.buyer, amount=34500)
        Offer.objects.filter(listing=listing).update(status='expired')
        due = r'by [A-Z][a-z]{2} \d+, \d{4}, \d+:\d\d [AP]M, Mountain time'
        texts = {(s['audience'], s['event']): s['text'] for s in build_samples()}
        self.assertRegex(texts[('Seller', 'offer_received')], due)
        self.assertRegex(texts[('Seller', 'offer_countered')], due)
