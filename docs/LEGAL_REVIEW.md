# Legal pages: what was checked, and what needs a lawyer

Checked on 2026-12-26 against the code on `feat/finish`. The Terms and Privacy pages are in
`vrc-web/src/app/terms/page.tsx` and `vrc-web/src/app/privacy/page.tsx`.

## Matches what the product does (checked in code)
- Commission 15% from the owner (`PLATFORM_COMMISSION_PERCENT`, default 15); renter service fee 0%; tax 0 until configured.
- Request-to-book: owner has 24 hours (`BOOKING_REQUEST_EXPIRY_HOURS`); renter has 60 minutes to pay (`BOOKING_PAYMENT_WINDOW_MINUTES`).
- Cancellation: flexible = full refund until 24 h before pickup, then 50%; strict = full until 7 days, 50% until 48 h,
  then none; nothing after pickup; owner/admin cancellations refund in full (`bookings/policy.py`).
- Deposit authorised about 24 h before pickup (`DEPOSIT_AUTH_LEAD_HOURS`); payout 24 h after the trip (`PAYOUT_DELAY_HOURS`).
- Sales: no payment, escrow, inspection or title transfer by VRC Rides; contacts shown after acceptance.
- Card data handled by Stripe only.

## Fixed in this round
- Privacy: the app's push notification token is now listed under device data.

## Needs a lawyer before going live (do not change these without legal advice)
1. **Liability and disputes (Terms 9).** The limitation of liability and the "VRC Rides reviews damage first" process
   need review for each US state and Canadian province where cars are listed, including Quebec consumer law.
2. **Insurance.** Many US states have peer-to-peer car sharing laws that put insurance duties on the platform itself
   (minimum cover during the trip, disclosures, record keeping). The Terms say "VRC Rides does not provide insurance";
   a lawyer must confirm this is allowed where cars are listed and what disclosures are required.
3. **Taxes.** Some states and provinces treat car-sharing platforms as marketplace facilitators that must collect rental
   or sales taxes. Tax is 0 until configured. Needs a tax adviser per region before launch.
4. **Quebec.** Law 25 (privacy) and the Charter of the French Language (terms and site in French for Quebec users).
5. **Minimum age.** Terms say 18; insurers commonly require 21 or 25 for drivers. Align with the insurance answer.
6. **Car sales.** Facilitating private sales may touch dealer or broker licensing rules in some states/provinces,
   and odometer/title disclosure rules. Confirm the "we only connect buyers and sellers" position.
7. **Privacy retention.** "As long as needed for legal, tax and dispute purposes" should become concrete periods
   (e.g. identity documents, trip photos, messages) once a lawyer sets them; the code supports
   `PRIVATE_FILE_RETENTION_DAYS`.
8. **CCPA/CPRA and PIPEDA wording**, the contact method for privacy requests, and whether a "Do not sell or share"
   link is needed. The product does not sell data and has no ad trackers. Product analytics (PostHog) is built in
   but off unless `NEXT_PUBLIC_POSTHOG_KEY` is set; if it is turned on, the Privacy page must name it first.
9. **Company name and address** on the Terms and Privacy pages (which DeepTrics entity operates the US and Canadian
   service) and governing law.
