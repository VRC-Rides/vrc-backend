from django.test import SimpleTestCase, override_settings

from notifications.emails import render

TRIP = dict(first_name='Riley', booking_id=7, vehicle_name='1977 Chevrolet Corvette',
            start_date='2027-01-08', end_date='2027-01-11', currency='USD')


class EmailWordingTests(SimpleTestCase):
    def test_saved_search_count_reads_in_plain_english(self):
        _, one = render('saved_search_match', dict(first_name='Riley', count=1, name='Convertibles', path='/vehicles'))
        _, three = render('saved_search_match', dict(first_name='Riley', count=3, name='Convertibles', path='/vehicles'))
        self.assertIn('1 new car matches your saved search "Convertibles"', one)
        self.assertIn('3 new cars match your saved search "Convertibles"', three)
        self.assertNotIn('(s)', one + three)

    def test_us_spelling_of_canceled(self):
        subject, _ = render('offer_cancelled', dict(listing_title='1979 Mercury Cougar'))
        self.assertEqual(subject, 'Deal canceled: 1979 Mercury Cougar')

    def test_message_email_quotes_the_sender(self):
        _, body = render('new_message', dict(first_name='Sam', sender='Riley', preview='Hi Sam, 10 works.', conversation_id=3))
        self.assertIn('Riley wrote:\n\n"Hi Sam, 10 works."', body)

    def test_declined_and_expired_subjects_name_the_car(self):
        # The car and the dates (a year only when it is not this year).
        self.assertRegex(render('booking_declined', TRIP)[0], r'^Not approved: 1977 Chevrolet Corvette, Jan 8 to 11(, 2027)?$')
        self.assertRegex(render('booking_expired', TRIP)[0], r'^Booking expired: 1977 Chevrolet Corvette, Jan 8 to 11(, 2027)?$')

    @override_settings(BOOKING_PAYMENT_WINDOW_MINUTES=45, BOOKING_REQUEST_EXPIRY_HOURS=12)
    def test_time_limits_come_from_settings(self):
        subject, body = render('booking_created', dict(TRIP, total_amount='612.40'))
        self.assertIn('the 1977 Chevrolet Corvette', body)
        self.assertIn('within 45 minutes', body)
        self.assertRegex(render('booking_accepted', TRIP)[0], r'^Request accepted: 1977 Chevrolet Corvette, Jan 8 to 11')
        self.assertIn('within 45 minutes', render('booking_accepted', TRIP)[1])
        self.assertIn('They have 12 hours to answer', render('booking_requested', TRIP)[1])
        self.assertIn('by Jan 9, 2027, 10:00 AM, Mountain time',
                      render('owner_booking_request', dict(TRIP, deadline='Jan 9, 2027, 10:00 AM, Mountain time'))[1])

    @override_settings(PAYOUT_DELAY_HOURS=48)
    def test_owner_confirmation_says_when_the_payout_will_be_sent(self):
        _, body = render('owner_booking_confirmed', dict(TRIP, amount='497.25'))
        self.assertIn('Your payout of $497.25 is sent 48 hours after the trip ends.', body)


class HtmlParagraphTests(SimpleTestCase):
    """Where a link becomes the button, the words left behind must still be a full sentence."""

    CTX = dict(TRIP, total_amount='612.40', amount='612.40', refund_amount='612.40', was_paid=True,
               cancelled_by='renter', reason='Plans changed.', kind="driver's license", sender='Riley',
               preview='See you at 10.', conversation_id=3, listing_id=4, listing_title='1979 Mercury Cougar',
               buyer_name='Riley D.', from_party='The seller', path='/dashboard/buying', count=2, name='Convertibles',
               claim_amount='350.00', description='A scratch.', decision='approved', capture_amount='350.00',
               rating=5, window_minutes=60, declined_text='The seller declined your offer.', subject='Alert',
               body='Check the payout page.')

    @override_settings(FRONTEND_BASE_URL='https://vrc.test')
    def test_every_paragraph_ends_like_a_sentence(self):
        import html as html_lib
        import re

        from notifications.emails import BUILDERS, SIMPLE
        from notifications.html_email import build_html

        for event in sorted(set(BUILDERS) | set(SIMPLE)):
            subject, body = render(event, dict(self.CTX))
            html = build_html(subject, body)
            content = html.split('</td></tr>', 2)[1]  # the message part, not the header or footer
            for para in re.findall(r'<p style="margin:0 0 16px 0;color:#1B1715;">(.*?)</p>', content, re.S):
                text = html_lib.unescape(re.sub(r'<[^>]+>', '', para)).strip()
                if text.startswith('Hi ') and text.endswith(','):
                    continue  # the greeting
                with self.subTest(event=event, text=text):
                    self.assertRegex(text, r'[.!?:"]$')


class InsuranceWordingTests(SimpleTestCase):
    """VRC Rides provides no insurance and never promises cover (2026-12-27)."""

    NOTE = 'VRC Rides does not provide insurance'

    def test_insurance_accepted_email_does_not_promise_cover(self):
        _, body = render('insurance_verified', dict(TRIP, window_minutes=30))
        self.assertIn(self.NOTE, body)
        self.assertIn('some policies do not cover', body)

    def test_booking_confirmed_email_asks_the_renter_to_check_their_cover(self):
        _, body = render('payment_succeeded', dict(TRIP, amount='$612.40'))
        self.assertIn(self.NOTE, body)
        self.assertIn('check with the insurer', body)

    def test_no_email_promises_cover(self):
        from notifications.emails import SIMPLE
        for key, (subject, body, _) in SIMPLE.items():
            text = f'{subject} {body}'.lower()
            for phrase in ("you're covered", 'you are covered', 'covered by the owner', 'fully covered'):
                self.assertNotIn(phrase, text, key)


class ApprovalRoundWordingTests(SimpleTestCase):
    """Email approval round wording."""

    def test_whole_deposit_taken_does_not_say_the_rest_is_released(self):
        ctx = {'booking_id': 1, 'claim_amount': '700.00', 'currency': 'USD', 'decision': 'approved',
               'capture_amount': '500.00', 'deposit_all_taken': True}
        _subject, body = render('damage_claim_decided_renter', ctx)
        self.assertIn('$500 is taken from your deposit', body)
        self.assertIn('the whole deposit', body)
        self.assertNotIn('rest is released', body)
        _subject, body = render('damage_claim_decided_renter', {**ctx, 'deposit_all_taken': False,
                                                                'capture_amount': '120.00'})
        self.assertIn('the rest is released', body)

    def test_insurance_note_says_some_policies_do_not(self):
        from notifications.emails import INSURANCE_NOTE

        self.assertIn('some policies do not cover renting or lending a car', INSURANCE_NOTE)
        self.assertNotIn('many policies', INSURANCE_NOTE)
