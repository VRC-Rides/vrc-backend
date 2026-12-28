# Guest booking, card hold and short sign-up: API

This is the contract the website and the app build against. Backend branch: `guest-booking`.

## 1. Sign-up

`POST /api/auth/register/` needs only `first_name`, `last_name`, `email`, `password`, `accept_terms`.
`country` is optional (default `US`) and `phone_number` is optional. Ask for phone and country later, when a
booking or a listing needs them (`PATCH /api/users/me/` with `phone_number`, `country`).

## 2. Booking states with the card hold

```
awaiting_payment --card held--> held --approved--> confirmed --> in_progress --> completed
       |                          |  \--refused (license / insurance / owner)--> declined   (hold released)
       |                          |   \--no answer by expires_at---------------> expired    (hold released)
       \--card not given in time--> expired          cancel at any point before the trip --> cancelled
```

* Every new booking starts in `awaiting_payment` (instant and request-to-book cars alike). `expires_at` is the end
  of the short card step (20 minutes): the dates are held only until then.
* The renter gives details, documents and card in one visit. The card is **held** (not charged): status `held`.
  `expires_at` is then the approval deadline (at most 24 hours, never after pickup).
* The card is charged when everything is approved: owner (instant cars are pre-approved), driver's license (self-drive
  cars) and insurance. Then status `confirmed`.
* Refused license, refused insurance proof or the owner declining: `declined`, hold released, dates free.
  Not answered by `expires_at`: `expired`, hold released.
* `requested` still exists for old bookings only; new bookings never use it.

New booking fields (`GET /api/bookings/<id>/`):

| field | meaning |
|---|---|
| `awaiting` | list of what a `held` booking waits for: `"owner"`, `"license"`, `"insurance"` (empty otherwise) |
| `owner_approved_at` | when the owner approved (instant cars: at booking) |
| `can_accept` | true for the car's owner while the booking is `held` and waits for `"owner"` (old `requested` too) |
| `hold_text` | "We hold $690.00 now. You are charged only when your booking is approved." Show it right above the pay button |
| `pickup_text`, `return_text` | "Mar 8, 2026, 10:00 AM, Mountain time" (car's own time zone) |
| `timezone_label` | "Mountain time" (never "America/Boise") |
| `is_guest` | the renter booked as a guest |

Owner actions: `POST /api/bookings/<id>/accept/` and `/decline/` work on `held` bookings that wait for the owner.

Payment: `POST /api/payments/` `{booking}` as today. The response's `provider_data` has `client_secret` and
`publishable_key`; the card form confirms it with Stripe as today (3-D Secure included). The PaymentIntent uses
manual capture, so after the card step the payment status is `authorized` ("Card held") and the booking `held`.
Payment statuses: `pending`, `authorized`, `succeeded`, `failed`, `canceled`, `refunded`.

* Declined card: payment `failed`; the renter may try another card until `expires_at`.
* Double clicks: send the same `Idempotency-Key` header; the same payment comes back.
* `GET /api/payments/<id>/status/` syncs with Stripe (use it after the card step).

### QA test payments (QA site only)

When `provider_data.test_mode` is true there is no Stripe: show a box titled **"Test payment, no real money"**
with two buttons, *Pay (test)* and *Decline (test)*, which call
`POST /api/payments/<id>/test_pay/` `{"outcome": "success" | "decline"}`. Never show this unless `test_mode` is true.

## 3. Checkout without an account

`GET /api/checkout/?vehicle=<id>&start_at=<iso>&end_at=<iso>[&package=<id>]` (or `start_date`/`end_date`). Open to
everyone; with a login it also says what we already have.

```json
{
  "vehicle": {"id": 5, "name": "1965 Ford Mustang", "image": "...", "city": "Boise", "instant_book": true,
              "drive_mode": "self_drive", "min_renter_age": 25},
  "start_at": "...", "end_at": "...", "pickup_text": "...", "return_text": "...", "timezone_label": "Mountain time",
  "quote": { ...same as /api/bookings/quote/... },
  "available": true, "problems": [],
  "needs": {"license": true, "insurance": false, "phone": true, "name": true},
  "have": {"license_status": null, "phone": false, "name": false},
  "hold_text": "We hold $690.00 now. You are charged only when your booking is approved.",
  "approval_text": "The owner approves each request. ...",
  "qa_tools": false
}
```

`needs.insurance` is true only when the owner's policy does not cover these dates. For a logged-in renter `needs`
already leaves out what we have (approved or pending license, phone, name), so the page skips it.

### Guest booking

`POST /api/guest/bookings/` (multipart). Limited per address and per email (HTTP 429 with a plain message).

Always: `vehicle`, `start_at`, `end_at` (or `start_date`, `end_date`), `package` (optional), `first_name`,
`last_name`, `email`, `phone`, `message` (optional, to the owner), `accept_terms` (must be true).

When `needs.license`: `license_number`, `issuing_country` (US/CA), `issuing_region` (e.g. ID, ON), `expiry_date`,
`date_of_birth`, `front_image`, `back_image`.

When `needs.insurance`: `insurance_provider`, `insurance_policy_number`, `insurance_document`.

QA only: `use_sample_documents=true` instead of the license and insurance fields; they are approved automatically.

Reply `201`:

```json
{"booking": { ...booking... }, "trip_token": "<secret>", "trip_link": "/trip/<secret>" , "payment_window_minutes": 20}
```

`trip_link` is present on QA only (QA sends no emails), so show it on screen there with a note
"QA sends no emails: this is the private link the guest would get by email." In production the link arrives by email.

The same checks as for an account apply: license (age on pickup day, valid through return), insurance, dates,
deposit. If the email already belongs to an account, the booking is still made as a guest booking and nothing
about that account is shown or changed.

### Trip link

Every guest call sends `Authorization: Trip <token>` (the `trip_token`, or the token from the link). Keep it in
memory or session storage, never in a URL other than `/trip/<token>`.

* `GET /api/guest/trip/` returns `{booking, payment, license_status, insurance_status, conversation_id,
  can_cancel, can_add_password, link_proven, email_hint, qa_tools}` for that trip only. When `link_proven` is false
  (the link the checkout page got back), "Add a password" is a button that emails a link (no password field);
  when true (link from the email, or QA's on-screen link) show a password field.
* With the same header these also work, for that trip only: `GET /api/bookings/<id>/`, `cancel_preview`, `cancel`,
  `requirements`, `insurance` (upload proof), `checks` (check-in / check-out photos), `receipt`,
  `POST /api/payments/`, `GET /api/payments/<id>/status/`, `test_pay` (QA),
  `GET/POST /api/conversations/` and `.../messages/` (messages with the owner about this trip),
  `GET/POST /api/licenses/` (own license).
  Anything else (selling, listing a car, offers, saved cars, other trips) answers 401: those need an account.
* `POST /api/guest/trip/replace/` revokes every link of the trip and returns a new `trip_token` (and emails it).
* `POST /api/guest/trip/lost/` `{email}` emails fresh links for that email's open guest trips. Always the same reply.
* `POST /api/guest/trip/keep/` `{password}`: "Add a password to keep your trips". Reply
  `{"status": "email_sent"}` when the link is not proven (password not needed) or when the email already has an
  account (never revealed on screen: the email tells the person to log in and open the link to add the trip), or,
  from a proven link with a free email, `{"status": "account_created", "user", "access", "refresh"}` (logged in;
  cookies set too). Show for email_sent: "We sent an email to finish." `log_in_to_add` is not used.
* `POST /api/guest/trip/claim/` (logged in, plus `X-Trip-Token: <token>` from an emailed link): moves the trip into
  the account when the account's email matches the guest email. `{"status": "added", "booking_id": 12}`.

Links cannot be guessed (256-bit), are stored hashed, expire 30 days after the return date, can be replaced, and open
only their own trip.

## 4. QA sample documents

QA only (`qa_tools: true` in `/api/checkout/`):

* `POST /api/licenses/sample/` gives the logged-in renter (or the trip-link guest) an approved sample license.
* `POST /api/bookings/<id>/insurance/` with `{"sample": true}` adds an approved sample insurance proof.

Show the button as **"Use sample documents"**. These endpoints answer 404 on the live site, and the server refuses to
start if the QA tools are switched on outside QA.

## 5. Admin

`GET /api/licenses/?status=pending` lists licenses whose renter has a held card first, soonest deadline first, with
`hold_deadline` (ISO time or null) on each license.
