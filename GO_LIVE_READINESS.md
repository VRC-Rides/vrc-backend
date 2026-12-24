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
1. **Stripe Connect, US and Canada.** Enable Connect (Express) in the live account, set the branding, and
   register two webhook destinations, both pointing at `/api/webhooks/stripe/`: one for platform events
   (`STRIPE_WEBHOOK_SECRET`) and one for connected-account events (`STRIPE_CONNECT_WEBHOOK_SECRET`).
   The platform destination must include `charge.updated` (it delivers the settlement currency used for
   payouts). Every owner account is created with the **full** service agreement, which is what US-Canada
   cross-border payouts need; the `recipient` agreement does not apply here. No change needed.
2. **Stripe test run, then a live-key test.** Run `python manage.py stripe_test_run` with a test key
   (see [STRIPE_TEST_RUN.md](STRIPE_TEST_RUN.md); it refuses anything but `sk_test_`). Then repeat with a
   small live charge: onboard a US and a Canadian owner, book, pay with 3-D Secure, cancel, refund from the
   admin screen, and confirm the 24h payout and the transfer currency.
2a. **Stripe Connect platform settings.** The test platform currently refuses to create owner
   accounts (see STRIPE_TEST_RUN.md, "Platform setting needed"). Owner onboarding, payouts and
   transfer currency cannot be verified until this is fixed in the Stripe Dashboard.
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
9. **Admin alerts and email.** Set `ADMIN_ALERT_EMAILS`, the email provider and the sender domain (SPF/DKIM).
   Admins are emailed for failed refunds (after 3 attempts), deposit holds that fail, payout currency
   problems and stopped scheduled jobs.
10. **Celery beat: exactly one instance.** Run one `beat` process next to the workers (see
    `docker-compose.yml` and DEPLOYMENT.md). Point an uptime monitor at `GET /health/jobs/` (503 when a
    scheduled job has stopped running).
11. **Owner transfers capability.** After deploying this release, run `python manage.py
    refresh_connect_accounts` once so existing owners' `capabilities.transfers` is recorded.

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
- A refund made directly in the Stripe dashboard (not Admin > Bookings) does not reverse the owner's transfer.
- "Reverse owner payout" on a lost dispute takes back everything left of the transfer, which is too much
  for a partial dispute (rare); there is no amount field yet.
- Playwright runs locally (`vrc-web/e2e/run-docker.sh`) but not in CI, because it needs the backend repo.
- Mobile was not run on a physical device or simulator; longer forms open the web app.
- Stripe test mode (Dec 2026): renter side passed for US and CA (3-D Secure, decline and retry, refund,
  dispute; a CAD charge settled in USD). Owner onboarding and payouts not run: see 2a.
- Legacy refunds made before this release carry no `refund_id` metadata at Stripe; the lookup after a
  definite error cannot match them (they were all recorded or alerted at the time).
