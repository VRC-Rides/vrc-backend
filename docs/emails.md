# Emails VRC Rides sends

Written from `notifications/catalog.py` (a test keeps the two in step). `send_email_samples` sends one sample of each, subjects numbered `[QA 01/NN] ...`.

Status: **exists** (already sent before this change), **new** (added and wired to its trigger), **template only** (written, nothing sends it yet).

All emails share one template (`notifications/templates/emails/base.html`): single column, up to 600 px wide, light and dark colours, readable with images off. Booking emails carry a facts block (car photo with its name as alt text, pickup and return with times and zone, total for the renter, and the pickup address and notes only where listed below). The exact pickup address is read from the booking when the email is sent and only goes to the renter or the owner of a confirmed or in-progress booking: events `payment_succeeded`, `trip_reminder`, `owner_trip_reminder`, `owner_booking_confirmed`, `check_in_done`. It is never stored with the notification and never sent before confirmation or after cancel. Replies go to vrcrides@gmail.com.


## Any account

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 01 | `email_verification` | Sign-up, or "send the link again". | exists |
| 02 | `welcome` | The person opens the confirm link and the address is confirmed for the first time. | new |
| 03 | `password_reset` | "Forgot password" for a known address. | exists |
| 04 | `password_changed` | Password changed from the reset link or from settings. | exists |
| 05 | `account_deletion_requested` | Not sent: deleting an account is one step today. Ready if deletion becomes a two-step request. | template only |
| 06 | `account_deleted` | Account deletion finished. Goes to the address the account had. | new |
| 07 | `account_suspended` | An admin suspended the account, with the reason. | new |
| 08 | `account_restored` | An admin restored a suspended account. | new |

## Guest

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 09 | `guest_trip_link` | A guest booking is made, or the guest asks for the link again. | exists |
| 10 | `guest_keep_trip` | After a guest trip, offers to keep the trip in an account. | exists |

## Renter

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 11 | `booking_created` | Booking started: add a card within the payment window. | exists |
| 12 | `booking_held` | Card held; waiting for the owner and/or document checks. | exists |
| 13 | `booking_owner_approved` | The owner approved; documents still pending. | exists |
| 14 | `booking_accepted` | Owner accepted a request; pay within the window. | exists |
| 15 | `payment_succeeded` | Held amount charged; booking confirmed. Carries the pickup address and notes. | exists |
| 16 | `payment_failed` | The card was declined. | exists |
| 17 | `booking_declined` | The owner or an admin did not approve; hold released. | exists |
| 18 | `booking_hold_expired` | Not approved in time; card hold released. | exists |
| 19 | `booking_expired` | Payment window ended before the booking was confirmed. | exists |
| 20 | `booking_cancelled` | A booking was canceled (by renter, owner or support). Never carries the address. | exists |
| 21 | `refund_issued` | A refund was issued. | exists |
| 22 | `verification_submitted` | Driver license (or identity) documents received. | exists |
| 23 | `verification_approved` | Driver license approved. | exists |
| 24 | `verification_rejected` | Driver license not approved, with the reason. | exists |
| 25 | `insurance_received` | The renter uploaded insurance proof. | new |
| 26 | `insurance_verified` | Insurance proof accepted. | exists |
| 27 | `insurance_rejected` | Insurance proof not accepted, with the reason. | exists |
| 28 | `trip_reminder` | A confirmed trip starts within 24 hours. Carries the address, time and notes. | exists |
| 29 | `booking_under_review` | The other side of an upcoming trip was suspended; the booking is reviewed. Says nothing about why. | new |
| 30 | `check_in_done` | The owner recorded the check-in. | new |
| 31 | `pickup_reminder` | The owner recorded the pickup and the renter has not confirmed it after 30 minutes. | new |
| 32 | `return_reminder` | The owner recorded the return and the renter has not confirmed it after 30 minutes. | new |
| 33 | `return_done` | The owner confirmed the return; the trip is complete. | new |
| 34 | `deposit_held` | The security deposit hold was placed. | new |
| 35 | `deposit_released` | The security deposit hold was released. | new |
| 36 | `deposit_declined` | The deposit hold was declined. | exists |
| 37 | `damage_claim_opened` | The owner opened a damage claim. | exists |
| 38 | `damage_claim_reminder` | The renter has not answered a damage claim after 24 hours. | new |
| 39 | `damage_claim_decided_renter` | An admin decided the damage claim. | exists |
| 40 | `new_message` | A new message after the previous one was read (one email per unread streak). | exists |
| 41 | `saved_search_match` | Daily check finds new cars for a saved search. | exists |
| 42 | `review_received` | The other side left a review. | exists |

## Owner

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 43 | `owner_booking_request` | A request needs the owner to accept or decline. | exists |
| 44 | `owner_booking_held` | A renter booked; confirmed once documents are approved. | exists |
| 45 | `owner_booking_expired` | A request was not approved in time; dates are free again. | exists |
| 46 | `owner_booking_confirmed` | A renter paid; the booking is confirmed. Carries the address. | exists |
| 47 | `owner_booking_cancelled` | A booking was canceled. Never carries the address. | exists |
| 48 | `owner_trip_reminder` | A confirmed trip starts within 24 hours. | exists |
| 49 | `check_in_done` | The renter recorded the check-in. | new |
| 50 | `pickup_reminder` | The renter recorded the pickup and the owner has not confirmed it after 30 minutes. | new |
| 51 | `return_reminder` | The renter recorded the return and the owner has not confirmed it after 30 minutes. | new |
| 52 | `return_done` | The renter recorded the return; the owner confirms it. | new |
| 53 | `owner_deposit_declined` | The renter's deposit hold was declined or could not be renewed. | exists |
| 54 | `damage_claim_answered` | The renter answered the owner's damage claim. | new |
| 55 | `damage_claim_decided_owner` | An admin decided the owner's damage claim. | exists |
| 56 | `owner_transfer_reversed` | A lost card dispute took money back from a payout. | exists |
| 57 | `claim_money_sent` | Damage claim money taken from the deposit was sent to the owner. | new |
| 58 | `payout_sent` | A payout was sent to the owner's Stripe account. | exists |
| 59 | `owner_payout_failed` | The bank payout failed. | exists |
| 60 | `verification_approved` | Owner identity verification approved. | exists |
| 61 | `verification_rejected` | Owner identity verification not approved, with the reason. | exists |
| 62 | `listing_hidden` | An admin hid a car or sale listing, with the reason. | new |
| 63 | `listing_restored` | An admin showed a hidden car or sale listing again. | new |

## Buyer

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 64 | `offer_countered` | The seller countered the buyer's offer. | exists |
| 65 | `offer_accepted_buyer` | The seller accepted the offer. | exists |
| 66 | `offer_declined` | The seller declined the offer. | exists |
| 67 | `offer_expired` | The offer expired without an answer. | exists |
| 68 | `offer_cancelled` | The seller marked the accepted deal as not going ahead. | exists |
| 69 | `offer_closed` | The offer was closed (listing sold or withdrawn). | exists |

## Seller

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 70 | `offer_received` | A buyer made an offer. | exists |
| 71 | `offer_countered` | The buyer countered the seller's counter-offer. | exists |
| 72 | `offer_accepted_seller` | The seller accepted an offer. | exists |
| 73 | `offer_declined` | The buyer declined the seller's counter-offer. | exists |
| 74 | `offer_expired` | A counter-offer expired without an answer. | exists |

## Admin

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 75 | `admin_alert` | License or insurance waiting, with the deadline (a card hold expires). | exists |
| 76 | `admin_alert` | Insurance proof uploaded. | exists |
| 77 | `admin_alert` | Damage claim, failed payout, deposit, dispute and scheduler alerts. | exists |

## Not sent

Older event keys still in the code and not triggered by anything: `booking_requested`, `kyc_approved`, `kyc_denied`.


## Notes

- Guest: every link in a guest's email opens their private trip link (`/trip/...`), made when the email is sent.
- Account deletion has one step, so the "requested" email is template only.
- Admin alerts also go to the addresses in `ADMIN_ALERT_EMAILS`.
- Money, booking-state and permission logic were not changed; the new emails are only notifications sent after an action succeeds.
