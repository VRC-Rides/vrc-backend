"""Every email, rendered with realistic values (including reasons typed with and without a full stop), must read
cleanly: no repeated words, no doubled punctuation, no empty values, photos that are absolute JPEG/PNG addresses,
links only to pages that exist, and no car or trip box in account emails."""

import re
from datetime import timedelta
from decimal import Decimal
from html import unescape

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from notifications.catalog import ACCOUNT_EVENTS, CATALOG, sample_context
from notifications.compose import compose_parts
from notifications.emails import (ACCOUNT_ONLY, clause, mileage_text, money_text, range_text, render, sentence)

SITE = 'https://qa.example.test'
API = 'https://api.qa.example.test'

# Pages of the website an email may link to (path patterns).
ROUTES = [r'/', r'/vehicles(/\d+)?', r'/buy(/\d+)?', r'/booking/payment', r'/dashboard', r'/dashboard/bookings/\d+',
          r'/dashboard/messages/\d+', r'/dashboard/selling/\d+', r'/dashboard/buying', r'/dashboard/payouts',
          r'/dashboard/identity', r'/dashboard/my-cars/new', r'/trip/[\w.-]+', r'/trip', r'/forgot-password',
          r'/reset-password', r'/verify-email', r'/admin', r'/admin/(approvals|claims|bookings|disputes|refunds|reports)']

TEXT_VALUES = {
    'reason': ['The car needs repairs.', 'the car needs repairs', 'Plans changed..', 'declined by the owner',
               "the driver's license was not approved"],
    'note': ['Photos show the scratch is new.', 'photos show the scratch is new'],
    'description': ['Scratch on the rear bumper.', 'scratch on the rear bumper'],
}


def _words(text: str) -> str:
    return re.sub(r'https?://\S+', ' ', text)


def problems(subject: str, text: str, html: str) -> list[str]:
    found = []
    plain = _words(f'{subject}\n{text}')
    rep = re.search(r'\b([A-Za-z]{2,})\s+\1\b', plain, re.I)
    if rep:
        found.append(f'repeated word: {rep.group(0)!r}')
    for pattern, what in ((r'\.\.(?!\.)', 'double full stop'), (r'\s[.,;:!?]', 'space before punctuation'),
                          (r'[,;:]\s*[.,;:]', 'empty value between marks'), (r'\{\w+\}', 'unfilled placeholder'),
                          (r'\bNone\b|\bnan\b', 'empty value shown as None'), (r'\$\s*(?:\.|,|$)', 'empty amount'),
                          (r'(?<![\w.])\.00\b', 'whole amount with .00'), (r'[ \t]{2,}', 'double space'),
                          (r'\b(of|for|by|to|with|from|is)\s*[.,:]', 'empty value after a word'),
                          (r'(?i)\ban admin\b', '"an admin" to a customer'), (r'#\d', 'booking number in the text')):
        target = plain if what != 'booking number in the text' else _words(subject)
        if what == 'empty value after a word':
            target = re.sub(r'\n', ' ', plain)
        m = re.search(pattern, target, re.M)
        if m:
            found.append(f'{what}: {target[max(0, m.start() - 30):m.end() + 10]!r}')
    for src in re.findall(r'<img[^>]+src="([^"]*)"', html):
        if not re.match(r'^https://[^/]+/.+\.(jpg|png)(\?.*)?$', unescape(src)):
            found.append(f'photo address is not an absolute JPEG/PNG: {src!r}')
    for href in re.findall(r'<a[^>]+href="([^"]*)"', html):
        url = unescape(href)
        if url.startswith(API + '/api/saved-searches/stop/'):
            continue
        if not url.startswith(SITE):
            found.append(f'link outside the site: {url!r}')
            continue
        path = url[len(SITE):].split('?')[0].split('#')[0] or '/'
        if not any(re.fullmatch(r, path) for r in ROUTES):
            found.append(f'link to a page that does not exist: {path!r}')
    return found


@override_settings(FRONTEND_BASE_URL=SITE, PUBLIC_API_URL=API)
class FormatTests(SimpleTestCase):
    def test_money_has_no_cents_on_whole_amounts(self):
        self.assertEqual(money_text('USD', '450.00'), '$450')
        self.assertEqual(money_text('USD', '612.40'), '$612.40')
        self.assertEqual(money_text('CAD', '18500'), 'CA$18,500')

    def test_short_date_range(self):
        from datetime import date

        today = date(2027, 1, 5)
        self.assertEqual(range_text('2027-03-12', '2027-03-15', today=today), 'Mar 12 to 15')
        self.assertEqual(range_text('2027-03-30', '2027-04-02', today=today), 'Mar 30 to Apr 2')
        self.assertEqual(range_text('2027-12-30', '2028-01-02', today=today), 'Dec 30, 2027 to Jan 2, 2028')

    def test_typed_text_becomes_one_sentence(self):
        for raw in ('The car needs repairs.', 'the car needs repairs', 'The car needs repairs..', '  the car needs repairs . '):
            self.assertEqual(sentence(raw), 'The car needs repairs.')
            self.assertEqual(clause(raw), 'the car needs repairs')
        self.assertEqual(sentence('Is the title clear?'), 'Is the title clear?')

    def test_mileage_in_miles_or_km(self):
        self.assertEqual(mileage_text(48210), '48,210 miles')
        self.assertEqual(mileage_text(77580, 'km'), '77,580 km')

    def test_verification_kind_is_not_said_twice(self):
        for kind in ("driver's license", 'owner verification'):
            for event in ('verification_submitted', 'verification_approved', 'verification_rejected'):
                subject, body = render(event, {'kind': kind, 'reason': 'The ownership document is not readable.'})
                self.assertNotRegex(f'{subject} {body}', r'(?i)verification verification')

    def test_reasons_never_end_with_two_full_stops(self):
        for event, key in (('booking_declined', 'reason'), ('booking_cancelled', 'reason'),
                           ('owner_booking_cancelled', 'reason'), ('verification_rejected', 'reason'),
                           ('insurance_rejected', 'reason'), ('owner_payout_failed', 'reason'),
                           ('offer_closed', 'reason'), ('damage_claim_decided_renter', 'note'),
                           ('damage_claim_opened', 'description')):
            for value in TEXT_VALUES[key]:
                ctx = sample_context({key: value, 'cancelled_by': 'owner', 'decision': 'approved',
                                      'kind': "driver's license", 'listing_title': '1979 Mercury Cougar',
                                      'amount': '18500.00', 'claim_amount': '450.00'})
                subject, body = render(event, ctx)
                self.assertNotIn('..', _words(body), f'{event} with {value!r}: {body}')

    def test_system_reasons_are_not_shown_as_a_reason(self):
        _s, body = render('booking_declined', sample_context({'reason': 'declined by the owner'}))
        self.assertNotIn('Reason', body)

    def test_subject_names_the_car_and_dates(self):
        subject, _b = render('payment_succeeded', sample_context({'amount': '612.40'}))
        self.assertRegex(subject, r'^Confirmed: 1977 Chevrolet Corvette, Mar 12 to 15')

    def test_dates_are_only_in_the_box(self):
        for _a, event, _s, _t, extra in CATALOG:
            if event in ACCOUNT_EVENTS:
                continue
            _subject, body = render(event, sample_context(extra))
            self.assertNotRegex(body, r'Mar 12, 2027|Mar 15, 2027', event)

    def test_claim_email_without_a_deposit_does_not_speak_of_a_hold(self):
        # Live QA, Dec 2026: a claim on a car with no deposit said the deposit stays on hold.
        extra = {'claim_amount': '150.00', 'description': 'Small dent.', 'answer_due_text': 'Dec 31, 9:19 AM MST'}
        _s, body = render('damage_claim_opened', sample_context({**extra, 'takeable': '0'}))
        self.assertIn('No deposit is held for this trip, so nothing can be taken from your card through VRC Rides.',
                      body)
        self.assertNotIn('stays on hold', body)
        _s, body = render('damage_claim_opened', sample_context({**extra, 'takeable': '150.00'}))
        self.assertIn('Only up to $150 can be taken through VRC Rides', body)
        self.assertIn('The deposit stays on hold until then.', body)

    def test_instant_confirmation_says_charged_without_a_hold(self):
        _s, body = render('payment_succeeded', sample_context({'amount': '612.40', 'was_held': False}))
        self.assertIn('We charged $612.40.', body)
        self.assertNotIn('held', body)
        _s, body = render('payment_succeeded', sample_context({'amount': '612.40', 'was_held': True}))
        self.assertIn('held on your card', body)

    def test_offer_emails_say_who_and_differ_when_over(self):
        base = {'listing_title': '1979 Mercury Cougar', 'listing_id': 9, 'amount': '18500.00'}
        declined = render('offer_declined', dict(base, side='buyer', path='/dashboard/buying'))
        expired = render('offer_expired', dict(base, side='buyer', path='/dashboard/buying'))
        closed = render('offer_closed', dict(base, reason='The car was sold.'))
        self.assertEqual(len({declined[0].split(':')[0], expired[0].split(':')[0], closed[0].split(':')[0]}), 3)
        self.assertIn('declined your offer of $18,500', declined[1])
        self.assertIn('did not answer in time', expired[1])
        self.assertIn('The car was sold.', closed[1])
        seller = render('offer_expired', dict(base, side='seller', path='/dashboard/selling/9'))
        self.assertIn('Your counter-offer of $18,500', seller[1])


@override_settings(FRONTEND_BASE_URL=SITE, PUBLIC_API_URL=API)
class EveryEmailTests(SimpleTestCase):
    def test_every_catalog_email_reads_cleanly(self):
        for _audience, event, _status, _trigger, extra in CATALOG:
            if event in ACCOUNT_EVENTS:
                continue
            for value in (None, 'With a full stop.', 'without a full stop'):
                ctx = sample_context(extra)
                if value and 'reason' in ctx:
                    ctx['reason'] = value
                parts = compose_parts(event, ctx, enrich_facts=False)
                found = problems(parts['subject'], parts['text'], parts['html'])
                self.assertEqual(found, [], f'{event}: {parts["subject"]}\n{parts["text"]}')

    def test_account_emails_never_carry_a_car_or_trip_box(self):
        for event in ACCOUNT_ONLY:
            if event in ACCOUNT_EVENTS:
                continue
            parts = compose_parts(event, sample_context({'kind': "driver's license", 'reason': 'Too dark.'}),
                                  enrich_facts=False)
            self.assertNotIn('class="card"', parts['html'], event)
            self.assertNotIn('Pickup', parts['text'], event)

    def test_long_link_only_where_people_may_need_to_copy_it(self):
        for event in ('payment_succeeded', 'booking_created', 'refund_issued', 'saved_search_match'):
            parts = compose_parts(event, sample_context({'amount': '612.40', 'count': 2, 'name': 'Convertibles',
                                                         'path': '/vehicles'}), enrich_facts=False)
            self.assertNotIn('copy this link', parts['html'], event)

    def test_badge_with_the_name_as_text(self):
        parts = compose_parts('welcome', {'first_name': 'Sam'}, enrich_facts=False)
        self.assertIn(f'{SITE}/images/brand/email-badge.png', parts['html'])
        self.assertRegex(parts['html'], r'>VRC Rides</td>')

    def test_refund_has_a_view_booking_button(self):
        parts = compose_parts('refund_issued', sample_context({'amount': '612.40'}), enrich_facts=False)
        self.assertIn('>View booking</a>', parts['html'])

    def test_ended_trip_box_is_marked(self):
        for event, tag in (('booking_cancelled', 'Canceled trip'), ('booking_declined', 'Not approved'),
                           ('booking_expired', 'Expired, not booked')):
            parts = compose_parts(event, sample_context({'cancelled_by': 'owner'}), enrich_facts=False)
            self.assertIn(tag, parts['html'], event)

    def test_booking_and_security_emails_have_no_unsubscribe(self):
        for event in ('payment_succeeded', 'booking_cancelled', 'payment_failed'):
            parts = compose_parts(event, sample_context({}), enrich_facts=False)
            self.assertEqual(parts['headers'], {})
            self.assertNotIn('Stop emails', parts['html'])


@override_settings(FRONTEND_BASE_URL=SITE, PUBLIC_API_URL=API)
class AccountEmailTests(SimpleTestCase):
    def test_password_changed_has_reset_button_and_support_address(self):
        from accounts.emails import password_changed_message
        from notifications.html_email import FOOTER_ACCOUNT, build_html
        from types import SimpleNamespace

        subject, body = password_changed_message(SimpleNamespace(first_name='Sam'))
        html = build_html(subject, body, footer_reason=FOOTER_ACCOUNT)
        self.assertIn('>Reset password</a>', html)
        self.assertIn('vrcrides@gmail.com', body)
        self.assertEqual(problems(subject, body, html), [])


@override_settings(FRONTEND_BASE_URL=SITE, PUBLIC_API_URL=API)
class RealRecordTests(TestCase):
    """Emails built from real records: offers, saved searches and canceled trips."""

    @classmethod
    def setUpTestData(cls):
        from vrcrides.testing import make_org, make_user

        cls.seller = make_user('seller@example.com', first_name='Lee')
        cls.org = make_org(cls.seller)
        cls.buyer = make_user('buyer@example.com', first_name='Jordan')

    def _listing(self):
        from marketplace.models import SaleListing

        return SaleListing.objects.create(organization=self.org, created_by=self.seller, year=1979, make='Mercury',
                                          model='Cougar',
                                          asking_price=Decimal('18500'), city='Boise', state='ID',
                                          status=SaleListing.Status.ACTIVE)

    def test_offer_email_shows_asking_price_amount_and_who(self):
        from marketplace.models import Offer

        listing = self._listing()
        offer = Offer.objects.create(listing=listing, buyer=self.buyer, amount=Decimal('17000'), currency='USD',
                                     expires_at=timezone.now() + timedelta(days=2))
        parts = compose_parts('offer_received', {'listing_title': listing.title, 'listing_id': listing.id,
                                                 'offer_id': offer.id, 'amount': '17000', 'buyer_name': 'Jordan'},
                              user=self.seller)
        self.assertIn('Asking price', parts['text'])
        self.assertIn('$18,500', parts['text'])
        self.assertIn('$17,000, from Jordan', parts['text'])
        parts = compose_parts('offer_declined', {'listing_title': listing.title, 'listing_id': listing.id,
                                                 'offer_id': offer.id, 'amount': '17000', 'path': '/dashboard/buying'},
                              user=self.buyer)
        self.assertIn('$17,000, your offer', parts['text'])
        self.assertIn('>View similar cars</a>', parts['html'])
        self.assertIn('Offer declined', parts['html'])

    def test_samples_use_a_real_offer_even_when_the_listing_has_no_creator(self):
        """Demo listings are made by the seed without created_by: the samples still find their offers."""
        from marketplace.models import Offer, SaleListing

        from .samples import Records

        listing = self._listing()
        SaleListing.objects.filter(pk=listing.pk).update(created_by=None)
        offer = Offer.objects.create(listing=listing, buyer=self.buyer, amount=Decimal('17000'), currency='USD',
                                     expires_at=timezone.now() + timedelta(days=2))
        self.assertEqual(Records().offer, offer)

    def test_counter_offer_samples_use_the_sellers_counter_offer(self):
        """Emails about the seller's counter-offer show that counter-offer, not the buyer's first offer."""
        from marketplace.models import Offer

        from .samples import Records, _context_for

        listing = self._listing()
        first = Offer.objects.create(listing=listing, buyer=self.buyer, amount=Decimal('16000'), currency='USD',
                                     status=Offer.Status.COUNTERED, expires_at=timezone.now() + timedelta(days=2))
        counter = Offer.objects.create(listing=listing, buyer=self.buyer, amount=Decimal('17500'), currency='USD',
                                       made_by=Offer.Party.SELLER, parent=first,
                                       expires_at=timezone.now() + timedelta(days=2))
        rec = Records()
        for audience, event in (('Buyer', 'offer_countered'), ('Seller', 'offer_declined'), ('Seller', 'offer_expired')):
            user, ctx, _ = _context_for(audience, event, {}, rec)
            self.assertEqual(ctx['offer_id'], counter.id, (audience, event))
            self.assertEqual(ctx['amount'], '17500.00')
        user, ctx, _ = _context_for('Seller', 'offer_received', {}, rec)
        self.assertEqual(ctx['offer_id'], first.id)
        parts = compose_parts('offer_expired', _context_for('Seller', 'offer_expired', {}, rec)[1], user=self.seller)
        self.assertIn('$17,500, your counter-offer', parts['text'])

    def test_admin_email_names_the_renter_and_the_deadline(self):
        from types import SimpleNamespace

        from bookings.models import Booking
        from vrcrides.testing import days_from_now, owner_with_car

        _owner, _org, car = owner_with_car()
        start = days_from_now(10)
        booking = Booking.objects.create(user=self.buyer, vehicle=car, start_at=start, end_at=start + timedelta(days=2),
                                         status=Booking.Status.HELD, total_amount=Decimal('400'), currency='USD',
                                         expires_at=timezone.now() + timedelta(hours=20))
        parts = compose_parts('admin_alert', {'subject': 'Documents to review before a card hold expires',
                                              'body': 'The renter\'s driver\'s license waits for review.',
                                              'booking_id': booking.id,
                                              'admin_path': f'/admin/approvals?tab=licenses&booking={booking.id}'},
                              user=SimpleNamespace(pk=None, role='admin'))
        self.assertIn('Renter: Jordan', parts['text'])
        self.assertIn('Decide by: ', parts['text'])
        self.assertIn(f'{SITE}/admin/approvals?tab=licenses&amp;booking={booking.id}', parts['html'])

    def test_saved_search_lists_cars_opens_the_search_and_can_be_stopped_without_login(self):
        from marketplace.models import SavedSearch

        listing = self._listing()
        listing.published_at = timezone.now()
        listing.save()
        saved = SavedSearch.objects.create(user=self.buyer, kind='buy', name='Cougars', params={'make': 'Mercury'})
        parts = compose_parts('saved_search_match', {'count': 1, 'name': 'Cougars', 'saved_search_id': saved.id},
                              user=self.buyer)
        self.assertIn(f'{SITE}/buy?make=Mercury', parts['html'])
        self.assertIn('1979 Mercury Cougar', parts['html'])
        self.assertIn('$18,500', parts['html'])
        self.assertIn('List-Unsubscribe', parts['headers'])
        # The plain-text part has the stop link too (mail apps that show text only).
        self.assertIn('Stop emails for this saved search: https://api.qa.example.test/api/saved-searches/stop/?t=',
                      parts['text'])
        url = re.search(r'href="(https://api\.qa\.example\.test/api/saved-searches/stop/[^"]+)"', parts['html']).group(1)
        path = unescape(url)[len(API):]
        self.assertEqual(self.client.get(path).status_code, 200)
        saved.refresh_from_db()
        self.assertTrue(saved.alerts_enabled, 'a plain visit (mail scanners) must not stop the emails')
        self.assertEqual(self.client.post(path, {'List-Unsubscribe': 'One-Click'}).status_code, 200)
        saved.refresh_from_db()
        self.assertFalse(saved.alerts_enabled)
        self.assertEqual(self.client.post('/api/saved-searches/stop/?t=forged').status_code, 404)
