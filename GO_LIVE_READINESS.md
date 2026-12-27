# VRC Rides: go-live readiness

Status of marketplace v1 (`feat/marketplace-v1` in vrc-backend, vrc-web and vrc-mobile) and what must happen
before real customers and real money. Everything below "Tested" was run; nothing here was tested with live keys.

## Tested (all with Stripe mocked)
- Backend: full Django suite on Postgres 16, `makemigrations --check`, and end-to-end API journeys
  (`bookings/tests_e2e.py`): list a 1977 car, approve the owner, rent, pay, complete, pay out 24h later;
  every cancellation policy window; the same account as owner and renter; a Canadian car priced and paid
  out in CAD; sell a car with an offer, a counter-offer and acceptance.
- Migrations: applied from `main` onto a database with existing rows.
- Web: typecheck, lint, production build; Playwright (desktop 1280x800 and phone 390x844) against the real
  API with seeded demo data and a fake Stripe: rent and pay, make an offer, admin queues, page screenshots.
- Mobile: typecheck, lint, `expo install --check`, Android and iOS bundle export. Not run on a device.

## Must do before launch
1. **Stripe Connect, US and Canada.** Complete the live-mode Connect platform profile (platform collects
   fees and is responsible for losses; owners are Express, Accounts v2 recipients) and set the branding.
   Register three event destinations (DEPLOYMENT.md 5.1): platform events and connected-account events on
   `/api/webhooks/stripe/` (`STRIPE_WEBHOOK_SECRET`, `STRIPE_CONNECT_WEBHOOK_SECRET`), and Accounts v2 thin
   events on `/api/webhooks/stripe/accounts/` (`STRIPE_ACCOUNTS_WEBHOOK_SECRET`). The platform destination
   must include `charge.updated` (settlement currency for payouts).
2. **Stripe test run, then a live-key test.** Run `python manage.py stripe_test_run` with a test key
   (see [STRIPE_TEST_RUN.md](STRIPE_TEST_RUN.md); it refuses anything but `sk_test_`). Then repeat with a
   small live charge: onboard a US and a Canadian owner, book, pay with 3-D Secure, cancel, refund from the
   admin screen, and confirm the 24h payout and the transfer currency.
2a. **LAUNCH BLOCKER: owner side NOT VERIFIED against real Stripe.** The test platform refuses owner
   accounts (`account_creation_losses_collector_unavailable`; see STRIPE_TEST_RUN.md). Until
   `stripe_connect_check` prints OK for US and CA and the full `stripe_test_run` passes, these are
   **NOT VERIFIED**: real owner onboarding (Accounts v2 + hosted link), owner readiness from real v2
   responses and v2 events (including whether Stripe reports `stripe_balance.payouts` for recipient
   accounts: it cannot be requested, and readiness requires it to be `active`), payout (transfer amount and currency, including a US platform paying a
   Canadian v2 recipient), refund after payout (owner share reversed), and a payout retry that finds an
   existing transfer. They are covered only by mocked tests. Do not launch owner payouts before then.
3. **Insurance.** Commercial cover for peer-to-peer rentals of collector cars in each state and province
   served. The app records the owner's policy and the renter's proof; it does not provide cover.
4. **Tax.** `TAX_RATES_JSON` ships empty. A tax adviser must set the rates per state and province (rental
   taxes, GST/HST/PST) and confirm who remits them. Consider Stripe Tax.
5. **Legal review.** Terms, privacy policy, cancellation policy text, rental agreement and the sale-listing
   disclaimer are drafts (flagged NEEDS LEGAL REVIEW in the PRs). Car sales are lead-gen only: no payment
   or escrow passes through VRC Rides; the wording must say so.
6. **Private storage.** Licences, insurance and KYC files are stored under `PRIVATE_MEDIA_ROOT` and served
   only to authorised users. Put that on an encrypted volume or a private bucket with backups and a
   retention rule.
7. **Error reporting.** Web uses `@sentry/nextjs` 11 and mobile `@sentry/react-native` 6.10 (the Expo 52
   version). Both are off until a DSN is set: create the projects and set `NEXT_PUBLIC_SENTRY_DSN` /
   `SENTRY_DSN` (web) and `EXPO_PUBLIC_SENTRY_DSN` (mobile, EAS secret).
8. **Home page photo.** The hero now uses a placeholder illustration; the old Unsplash link was dead.
   Add a licensed photo.
9. **Admin alerts and email.** Set `ADMIN_ALERT_EMAILS`, `SUPPORT_EMAIL` (contact-form inbox), the email provider and the sender domain (SPF/DKIM).
   Admins are emailed for failed refunds (after 3 attempts), deposit holds that fail, payout currency
   problems and stopped scheduled jobs.
10. **Celery beat: exactly one instance.** Run one `beat` process next to the workers (see
    `docker-compose.yml` and DEPLOYMENT.md). Point an uptime monitor at `GET /health/jobs/` (503 when a
    scheduled job has stopped running).
11. **Owner transfers capability.** After deploying this release, run `python manage.py
    refresh_connect_accounts` once so existing owners' `capabilities.transfers` is recorded.

## Accounts, files and staging (feat/launch-complete, Dec 2026)
Tested by the backend suite (Postgres 16; S3 with moto), Playwright and the Android emulator run.
- Passwords: forgot/reset (1-hour single-use links, same answer for every email, per-IP and per-email
  limits), change; a change or reset signs out every other session (token `sv` claim).
- Email verification required for booking, listing, sale listings, offers and messaging. Accounts that
  existed before get 30 days (`email_verification_deadline`); admins and seed users count as verified.
- Account deletion is blocked by open trips, unpaid owner payouts, open claims or disputes. Deleting
  anonymizes the user row (email, names, phone), ends sessions, deletes licence/ID/ownership documents,
  insurance proofs, car and sale photos, sale paperwork, favourites, saved searches, push devices and
  notification rows, unlists cars (address and plate removed), withdraws listings and open offers, and
  clears the user's message texts, offer notes and booking notes. **Kept** (records we must retain): bookings, payments, refunds,
  payouts, disputes, deposits, reviews (shown as a deleted member), trip and claim photos (until the
  retention job removes them), the Stripe customer id on the user row, audit log entries.
  "Download my data" returns JSON of the user's own records; files are listed, not attached.
- Files: `STORAGE_BACKEND=s3` (public + private encrypted bucket, signed links after the permission
  check), `move_files_to_storage`, retention job off by default. Not tested against a real bucket.
- Photos re-encoded without metadata (GPS removed); car/sale photos max 2048 px.
- Map search: approximate coordinates (2 decimals); without a geocoding key only cities in the built-in
  table get a position. Not tested against the live Mapbox API.
- Push: Expo push service, per-user settings, trip reminders 24h ahead. Not tested on a real device.
- Set `NUM_PROXIES` (1 behind one proxy) in staging/production so rate limits see the real client IP.
- Staging: `deploy/staging/` (Compose, one beat, migrations on release, nightly backups; restore test
  run locally and passed). Not deployed.

## Production environment (carried over from the earlier checklist)
- Production `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, `COOKIE_SECURE=True`, HTTPS-only
  `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS`; `RAZORPAY_ENABLED=false`. See `.env.example`.
- Point the load balancer at `GET /health/live/` (liveness) and `GET /health/ready/` (readiness + DB).
- Celery workers and exactly one beat running against Redis (`CELERY_TASK_ALWAYS_EAGER` off): payouts,
  refund retries, settlement re-checks, request and payment expiry, deposit holds and trip completion all
  run as scheduled jobs. `GET /health/jobs/` reports a stopped job.
- Public media on object storage; rate limiting or a WAF in front; database backups and monitoring.
- Full architect checklist: [docs/architecture/go-live-production.md](docs/architecture/go-live-production.md).

## Fixed in launch hardening (tests in `payments/tests_launch.py`, `vrcrides/tests_launch.py`)
- Failed automatic refunds (cancellation, late payment, sold listing) are recorded and retried on a schedule
  with the same idempotency key; admins are alerted after 3 failures.
- A payout retry after a partial refund first looks up the existing transfer for that payment, records it and
  reverses any difference; it never sends a second transfer.
- Payouts held for "Waiting for Stripe settlement" are re-checked every 30 minutes (other holds untouched).
- Owner readiness, for listing and payout, also requires `capabilities.transfers` to be active.
- Lost dispute after payout: admins reverse the owner's transfer from the Disputes page (audited; never
  automatic).
- Deposit hold or re-authorisation failure alerts the admin and the owner.
- Cookie-authenticated writes need a CSRF token (web sends it); Bearer clients and webhooks are unaffected.
- Celery beat is in `docker-compose.yml` (one instance) with a stale-job alert and `/health/jobs/`.

## Known gaps (not blockers for a test launch)
- A failed refund reported by webhook does not roll back the booking's refund status.
- Failed automatic refunds block that owner's payout until an admin resolves them in Admin > Refunds
  (Retry, or Link to an existing Stripe refund).
- Playwright CI job exists in vrc-web but is skipped (with a warning) until a read-only deploy key for
  vrc-backend is added as `BACKEND_DEPLOY_KEY`; deploy keys are disabled at the VRC-Rides org level.
- Mobile ran on an Android emulator (Expo Go): sign up, browse, list a car with a photo, request a
  booking, message. Not run on iOS or a physical device; push needs an EAS project and a real device.
- Stripe test mode (Dec 2026): renter side passed for US and CA (3-D Secure, decline and retry, refund,
  dispute; a CAD charge settled in USD). Owner onboarding and payouts NOT VERIFIED: see 2a.
- Legacy refunds made before this release carry no `refund_id` metadata at Stripe; the lookup after a
  definite error cannot match them (they were all recorded or alerted at the time).
