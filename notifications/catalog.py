"""Every email the product sends: audience, event key, what triggers it, and a sample for the QA command.

docs/emails.md is written from this list; a test keeps the two in step. Sample data is made up: example cars,
amounts, dates and an example address. No real people."""

EXISTS, NEW, TEMPLATE_ONLY = 'exists', 'new', 'template only'
ACCOUNT_EVENTS = ('email_verification', 'password_reset', 'password_changed', 'account_deleted')

CAR = '1977 Chevrolet Corvette'
BASE = {
    'first_name': 'Sam', 'booking_id': 1042, 'vehicle_name': CAR, 'currency': 'USD',
    'start_date': '2027-03-12', 'end_date': '2027-03-15', 'total_amount': '612.40', 'amount': '612.40',
    'pickup_text': 'Mar 12, 2027, 10:00 AM, Mountain time', 'return_text': 'Mar 15, 2027, 10:00 AM, Mountain time',
    'facts_total': '$612.40', 'deadline': 'Mar 10, 2027, 6:00 PM, Mountain time',
}
ADDRESS = {'address': '1200 Example Street, Boise, ID 83702', 'pickup_notes': 'Gate code 0000. Park beside the blue garage door.'}
LISTING = {'listing_title': '1979 Mercury Cougar', 'listing_id': 9, 'amount': '18500.00'}

# (audience, event, status, trigger, sample context additions)
CATALOG = [
    ('Any account', 'email_verification', EXISTS, 'Sign-up, or "send the link again".', {}),
    ('Any account', 'welcome', NEW, 'The person opens the confirm link and the address is confirmed for the first time.', {}),
    ('Any account', 'password_reset', EXISTS, '"Forgot password" for a known address.', {}),
    ('Any account', 'password_changed', EXISTS, 'Password changed from the reset link or from settings.', {}),
    ('Any account', 'account_deletion_requested', TEMPLATE_ONLY, 'Not sent: deleting an account is one step today. Ready if deletion becomes a two-step request.', {}),
    ('Any account', 'account_deleted', NEW, 'Account deletion finished. Goes to the address the account had.', {}),
    ('Any account', 'account_suspended', NEW, 'An admin suspended the account, with the reason.', {'reason': 'Several reports of asking for payment outside VRC Rides.'}),
    ('Any account', 'account_restored', NEW, 'An admin restored a suspended account.', {}),
    ('Guest', 'guest_trip_link', EXISTS, 'A guest booking is made, or the guest asks for the link again.', {'vehicle_name': CAR}),
    ('Guest', 'guest_keep_trip', EXISTS, 'After a guest trip, offers to keep the trip in an account.', {'has_account': False}),
    ('Renter', 'booking_created', EXISTS, 'Booking started: add a card within the payment window.',
     {'charge_note': "We hold $612.40 now and charge it once your driver's license is checked. "
                     'No owner approval is needed.'}),
    ('Renter', 'booking_held', EXISTS, 'Card held; waiting for the owner and/or document checks.', {'waiting_for': "the owner's approval and your driver's license check"}),
    ('Renter', 'booking_owner_approved', EXISTS, 'The owner approved; documents still pending.', {}),
    ('Renter', 'booking_accepted', EXISTS, 'Owner accepted a request; pay within the window.', {'payment_minutes': 30}),
    ('Renter', 'payment_succeeded', EXISTS, 'Held amount charged; booking confirmed. Carries the pickup address and notes.', ADDRESS),
    ('Renter', 'payment_failed', EXISTS, 'The card was declined.', {}),
    ('Renter', 'booking_declined', EXISTS, 'The owner or an admin did not approve; hold released.', {'reason': 'The car is not available on those dates.'}),
    ('Renter', 'booking_hold_expired', EXISTS, 'Not approved in time; card hold released.', {}),
    ('Renter', 'booking_expired', EXISTS, 'Payment window ended before the booking was confirmed.', {}),
    ('Renter', 'booking_cancelled', EXISTS, 'A booking was canceled (by renter, owner or support). Never carries the address.', {'cancelled_by': 'owner', 'refund_amount': '612.40', 'was_paid': True, 'reason': 'The car needs repairs.'}),
    ('Renter', 'refund_issued', EXISTS, 'A refund was issued.', {'amount': '612.40'}),
    ('Renter', 'verification_submitted', EXISTS, 'Driver license (or identity) documents received.', {'kind': "driver's license"}),
    ('Renter', 'verification_approved', EXISTS, 'Driver license approved.', {'kind': "driver's license"}),
    ('Renter', 'verification_rejected', EXISTS, 'Driver license not approved, with the reason.', {'kind': "driver's license", 'reason': 'The photo of the back is too dark to read.'}),
    ('Renter', 'insurance_received', NEW, 'The renter uploaded insurance proof.', {}),
    ('Renter', 'insurance_verified', EXISTS, 'Insurance proof accepted.', {}),
    ('Renter', 'insurance_rejected', EXISTS, 'Insurance proof not accepted, with the reason.', {'reason': 'The policy ends before the trip.', 'hold_released': False}),
    ('Renter', 'trip_reminder', EXISTS, 'A confirmed trip starts within 24 hours. Carries the address, time and notes.', ADDRESS),
    ('Renter', 'booking_under_review', NEW, 'The other side of an upcoming trip was suspended; the booking is reviewed. Says nothing about why.', {}),
    ('Renter', 'check_in_done', NEW, 'The owner recorded the check-in.', dict(ADDRESS, by='owner', mileage=48210)),
    ('Renter', 'pickup_reminder', NEW, 'The owner recorded the pickup and the renter has not confirmed it after 30 minutes.', {'by': 'owner'}),
    ('Renter', 'return_reminder', NEW, 'The owner recorded the return and the renter has not confirmed it after 30 minutes.', {'by': 'owner'}),
    ('Renter', 'return_done', NEW, 'The owner confirmed the return; the trip is complete.', {'by': 'owner'}),
    ('Renter', 'deposit_held', NEW, 'The security deposit hold was placed.', {'amount': '300.00'}),
    ('Renter', 'deposit_released', NEW, 'The security deposit hold was released.', {'amount': '300.00'}),
    ('Renter', 'deposit_declined', EXISTS, 'The deposit hold was declined.', {'amount': '300.00'}),
    ('Renter', 'damage_claim_opened', EXISTS, 'The owner opened a damage claim.', {'claim_amount': '450.00', 'description': 'Scratch on the rear bumper.', 'takeable': '300.00', 'answer_due_text': 'Jan 12, 2027, 6:00 PM PST'}),
    ('Renter', 'damage_claim_reminder', NEW, 'The renter has not answered a damage claim after 24 hours.', {'claim_amount': '450.00', 'answer_due_text': 'Jan 12, 2027, 6:00 PM PST'}),
    ('Renter', 'damage_claim_decided_renter', EXISTS, 'An admin decided the damage claim.', {'claim_amount': '450.00', 'decision': 'approved', 'capture_amount': '200.00', 'note': 'Photos show the scratch is new.'}),
    ('Renter', 'new_message', EXISTS, 'A new message after the previous one was read (one email per unread streak).', {'sender': 'Alex', 'preview': 'Gate code is 0000. See you at ten.', 'conversation_id': 7}),
    ('Renter', 'saved_search_match', EXISTS, 'Daily check finds new cars for a saved search.', {'count': 3, 'name': 'Convertibles', 'path': '/vehicles'}),
    ('Renter', 'review_received', EXISTS, 'The other side left a review.', {'rating': 5}),
    ('Owner', 'owner_booking_request', EXISTS, 'A request needs the owner to accept or decline.', {}),
    ('Owner', 'owner_booking_held', EXISTS, 'A renter booked; confirmed once documents are approved.', {}),
    ('Owner', 'owner_booking_expired', EXISTS, 'A request was not approved in time; dates are free again.', {}),
    ('Owner', 'owner_booking_confirmed', EXISTS, 'A renter paid; the booking is confirmed. Carries the address.', dict(ADDRESS, amount='575.66')),
    ('Owner', 'owner_booking_cancelled', EXISTS, 'A booking was canceled. Never carries the address.', {'cancelled_by': 'renter', 'reason': 'Plans changed.'}),
    ('Owner', 'owner_trip_reminder', EXISTS, 'A confirmed trip starts within 24 hours.', ADDRESS),
    ('Owner', 'check_in_done', NEW, 'The renter recorded the check-in.', dict(ADDRESS, by='renter', mileage=48210)),
    ('Owner', 'pickup_reminder', NEW, 'The renter recorded the pickup and the owner has not confirmed it after 30 minutes.', {'by': 'renter'}),
    ('Owner', 'return_reminder', NEW, 'The renter recorded the return and the owner has not confirmed it after 30 minutes.', {'by': 'renter'}),
    ('Owner', 'return_done', NEW, 'The renter recorded the return; the owner confirms it.', {'by': 'renter'}),
    ('Owner', 'owner_deposit_declined', EXISTS, "The renter's deposit hold was declined or could not be renewed.", {}),
    ('Owner', 'damage_claim_answered', NEW, 'The renter answered the owner\'s damage claim.', {'claim_amount': '450.00'}),
    ('Owner', 'damage_claim_decided_owner', EXISTS, 'An admin decided the owner\'s damage claim.', {'claim_amount': '450.00', 'decision': 'approved', 'capture_amount': '200.00'}),
    ('Owner', 'owner_transfer_reversed', EXISTS, 'A lost card dispute took money back from a payout.', {'amount': '575.66'}),
    ('Owner', 'claim_money_sent', NEW, 'Damage claim money taken from the deposit was sent to the owner.', {'amount': '200.00'}),
    ('Owner', 'payout_sent', EXISTS, 'A payout was sent to the owner\'s Stripe account.', {'amount': '575.66'}),
    ('Owner', 'owner_payout_failed', EXISTS, 'The bank payout failed.', {'reason': 'The bank account was closed'}),
    ('Owner', 'verification_approved', EXISTS, 'Owner identity verification approved.', {'kind': 'owner verification'}),
    ('Owner', 'verification_rejected', EXISTS, 'Owner identity verification not approved, with the reason.', {'kind': 'owner verification', 'reason': 'The ownership document is not readable.'}),
    ('Owner', 'listing_hidden', NEW, 'An admin hid a car or sale listing, with the reason.', {'listing_name': '1965 Ford Mustang Convertible', 'what': 'car', 'reason': 'The photos show a different car.'}),
    ('Owner', 'listing_restored', NEW, 'An admin showed a hidden car or sale listing again.', {'listing_name': '1965 Ford Mustang Convertible', 'what': 'car'}),
    ('Buyer', 'offer_countered', EXISTS, 'The seller countered the buyer\'s offer.', dict(LISTING, from_party='The seller', path='/dashboard/buying', message='I can do a little lower.')),
    ('Buyer', 'offer_accepted_buyer', EXISTS, 'The seller accepted the offer.', LISTING),
    ('Buyer', 'offer_declined', EXISTS, 'The seller declined the offer.', dict(LISTING, path='/dashboard/buying', declined_text='The seller declined your offer.')),
    ('Buyer', 'offer_expired', EXISTS, 'The offer expired without an answer.', dict(LISTING, path='/dashboard/buying')),
    ('Buyer', 'offer_cancelled', EXISTS, 'The seller marked the accepted deal as not going ahead.', dict(LISTING, reason='The buyer stopped answering.')),
    ('Buyer', 'offer_closed', EXISTS, 'The offer was closed (listing sold or withdrawn).', dict(LISTING, reason='The listing was sold to another buyer.')),
    ('Seller', 'offer_received', EXISTS, 'A buyer made an offer.', dict(LISTING, buyer_name='Jordan', message='Is the title clear?')),
    ('Seller', 'offer_countered', EXISTS, 'The buyer countered the seller\'s counter-offer.', dict(LISTING, from_party='The buyer', path='/dashboard/selling/9')),
    ('Seller', 'offer_accepted_seller', EXISTS, 'The seller accepted an offer.', LISTING),
    ('Seller', 'offer_declined', EXISTS, 'The buyer declined the seller\'s counter-offer.', dict(LISTING, path='/dashboard/selling/9', declined_text='The buyer declined your counter-offer.')),
    ('Seller', 'offer_expired', EXISTS, 'A counter-offer expired without an answer.', dict(LISTING, path='/dashboard/selling/9')),
    ('Admin', 'admin_alert', EXISTS, 'License or insurance waiting, with the deadline (a card hold expires).',
     {'subject': 'Documents to review before a card hold expires',
      'body': "The renter's driver's license waits for review. Approve or reject it before the card hold ends, "
              "or the booking expires."}),
    ('Admin', 'admin_alert', EXISTS, 'Insurance proof uploaded.',
     {'subject': 'Insurance proof to review',
      'body': 'The renter uploaded insurance proof (Example Mutual). Their card is held until you verify or reject it.'}),
    ('Admin', 'admin_alert', EXISTS, 'Damage claim, failed payout, deposit, dispute and scheduler alerts.',
     {'subject': 'Damage claim opened', 'body': 'The owner opened a damage claim of $450. The deposit release is '
                                                'paused until you decide.'}),
]

# Defined in the code but not sent by anything (older names kept for existing tests and data).
LEGACY_EVENTS = ('booking_requested', 'kyc_approved', 'kyc_denied')


def sample_context(extra: dict) -> dict:
    return {**BASE, **extra}
