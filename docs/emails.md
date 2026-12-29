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

## Guest

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 07 | `guest_trip_link` | A guest booking is made, or the guest asks for the link again. | exists |
| 08 | `guest_keep_trip` | After a guest trip, offers to keep the trip in an account. | exists |

## Renter

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 09 | `booking_created` | Booking started: add a card within the payment window. | exists |
| 10 | `booking_held` | Card held; waiting for the owner and/or document checks. | exists |
| 11 | `booking_owner_approved` | The owner approved; documents still pending. | exists |
| 12 | `booking_accepted` | Owner accepted a request; pay within the window. | exists |
| 13 | `payment_succeeded` | Held amount charged; booking confirmed. Carries the pickup address and notes. | exists |
| 14 | `payment_failed` | The card was declined. | exists |
| 15 | `booking_declined` | The owner or an admin did not approve; hold released. | exists |
| 16 | `booking_hold_expired` | Not approved in time; card hold released. | exists |
| 17 | `booking_expired` | Payment window ended before the booking was confirmed. | exists |
| 18 | `booking_cancelled` | A booking was canceled (by renter, owner or support). Never carries the address. | exists |
| 19 | `refund_issued` | A refund was issued. | exists |
| 20 | `verification_submitted` | Driver license (or identity) documents received. | exists |
| 21 | `verification_approved` | Driver license approved. | exists |
| 22 | `verification_rejected` | Driver license not approved, with the reason. | exists |
| 23 | `insurance_received` | The renter uploaded insurance proof. | new |
| 24 | `insurance_verified` | Insurance proof accepted. | exists |
| 25 | `insurance_rejected` | Insurance proof not accepted, with the reason. | exists |
| 26 | `trip_reminder` | A confirmed trip starts within 24 hours. Carries the address, time and notes. | exists |
| 27 | `check_in_done` | The owner recorded the check-in. | new |
| 28 | `pickup_reminder` | The owner recorded the pickup and the renter has not confirmed it after 30 minutes. | new |
| 29 | `return_reminder` | The owner recorded the return and the renter has not confirmed it after 30 minutes. | new |
| 30 | `return_done` | The owner confirmed the return; the trip is complete. | new |
| 31 | `deposit_held` | The security deposit hold was placed. | new |
| 32 | `deposit_released` | The security deposit hold was released. | new |
| 33 | `deposit_declined` | The deposit hold was declined. | exists |
| 34 | `damage_claim_opened` | The owner opened a damage claim. | exists |
| 35 | `damage_claim_reminder` | The renter has not answered a damage claim after 24 hours. | new |
| 36 | `damage_claim_decided_renter` | An admin decided the damage claim. | exists |
| 37 | `new_message` | A new message after the previous one was read (one email per unread streak). | exists |
| 38 | `saved_search_match` | Daily check finds new cars for a saved search. | exists |
| 39 | `review_received` | The other side left a review. | exists |

## Owner

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 40 | `owner_booking_request` | A request needs the owner to accept or decline. | exists |
| 41 | `owner_booking_held` | A renter booked; confirmed once documents are approved. | exists |
| 42 | `owner_booking_expired` | A request was not approved in time; dates are free again. | exists |
| 43 | `owner_booking_confirmed` | A renter paid; the booking is confirmed. Carries the address. | exists |
| 44 | `owner_booking_cancelled` | A booking was canceled. Never carries the address. | exists |
| 45 | `owner_trip_reminder` | A confirmed trip starts within 24 hours. | exists |
| 46 | `check_in_done` | The renter recorded the check-in. | new |
| 47 | `pickup_reminder` | The renter recorded the pickup and the owner has not confirmed it after 30 minutes. | new |
| 48 | `return_reminder` | The renter recorded the return and the owner has not confirmed it after 30 minutes. | new |
| 49 | `return_done` | The renter recorded the return; the owner confirms it. | new |
| 50 | `owner_deposit_declined` | The renter's deposit hold was declined or could not be renewed. | exists |
| 51 | `damage_claim_answered` | The renter answered the owner's damage claim. | new |
| 52 | `damage_claim_decided_owner` | An admin decided the owner's damage claim. | exists |
| 53 | `owner_transfer_reversed` | A lost card dispute took money back from a payout. | exists |
| 54 | `payout_sent` | A payout was sent to the owner's Stripe account. | exists |
| 55 | `owner_payout_failed` | The bank payout failed. | exists |
| 56 | `verification_approved` | Owner identity verification approved. | exists |
| 57 | `verification_rejected` | Owner identity verification not approved, with the reason. | exists |

## Buyer

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 58 | `offer_countered` | The seller countered the buyer's offer. | exists |
| 59 | `offer_accepted_buyer` | The seller accepted the offer. | exists |
| 60 | `offer_declined` | The seller declined the offer. | exists |
| 61 | `offer_expired` | The offer expired without an answer. | exists |
| 62 | `offer_cancelled` | The seller marked the accepted deal as not going ahead. | exists |
| 63 | `offer_closed` | The offer was closed (listing sold or withdrawn). | exists |

## Seller

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 64 | `offer_received` | A buyer made an offer. | exists |
| 65 | `offer_countered` | The buyer countered the seller's counter-offer. | exists |
| 66 | `offer_accepted_seller` | The seller accepted an offer. | exists |
| 67 | `offer_declined` | The buyer declined the seller's counter-offer. | exists |
| 68 | `offer_expired` | A counter-offer expired without an answer. | exists |

## Admin

| No. | Event key | Trigger | Status |
|---|---|---|---|
| 69 | `admin_alert` | License or insurance waiting, with the deadline (a card hold expires). | exists |
| 70 | `admin_alert` | Insurance proof uploaded. | exists |
| 71 | `admin_alert` | Damage claim, failed payout, deposit, dispute and scheduler alerts. | exists |

## Not sent

Older event keys still in the code and not triggered by anything: `booking_requested`, `kyc_approved`, `kyc_denied`.


## Notes

- Guest: every link in a guest's email opens their private trip link (`/trip/...`), made when the email is sent.
- Account deletion has one step, so the "requested" email is template only.
- Admin alerts also go to the addresses in `ADMIN_ALERT_EMAILS`.
- Money, booking-state and permission logic were not changed; the new emails are only notifications sent after an action succeeds.
