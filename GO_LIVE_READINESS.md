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
   (`STRIPE_WEBHOOK_SECRET`) and one for connected-account events (`STRIPE_CONNECT_WEBHOOK_SECRET`). The code creates every owner account with the full service agreement.
   **Check with Stripe whether owners outside the platform's country need the `recipient` service agreement
   for cross-border transfers** (for example a US platform paying a Canadian owner). If so, Canadian owners
   need `tos_acceptance.service_agreement = recipient`; this is a small change in `payments/connect.py`.
2. **Live-key test.** In Stripe test mode, then with a small live charge: onboard a US and a Canadian owner,
   book, pay with 3-D Secure, cancel under each policy, refund from the admin screen, and confirm the 24h
   payout and the transfer currency.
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
7. **Error reporting.** Sentry was removed from web (no Next 16 SDK at the time) and mobile (`sentry-expo`
   is deprecated). Add `@sentry/nextjs` once it supports Next 16 and `@sentry/react-native` for mobile.
8. **Home page photo.** The hero now uses a placeholder illustration; the old Unsplash link was dead.
   Add a licensed photo.
9. **Admin alerts and email.** Set `ADMIN_ALERT_EMAILS`, the email provider and the sender domain (SPF/DKIM).

## Production environment (carried over from the earlier checklist)
- Production `SECRET_KEY`, `DEBUG=False`, `ALLOWED_HOSTS`, `COOKIE_SECURE=True`, HTTPS-only
  `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS`; `RAZORPAY_ENABLED=false`. See `.env.example`.
- Point the load balancer at `GET /health/live/` (liveness) and `GET /health/ready/` (readiness + DB).
- Celery workers and beat running against Redis (`CELERY_TASK_ALWAYS_EAGER` off): payouts, request and
  payment expiry, deposit holds and trip completion all run as scheduled jobs.
- Public media on object storage; rate limiting or a WAF in front; database backups and monitoring.
- Full architect checklist: [docs/architecture/go-live-production.md](docs/architecture/go-live-production.md).

## Known gaps (from the independent review; not blockers for a test launch)
- A late payment on a cancelled booking is refunded automatically; if that Stripe refund call fails, it is
  logged but not retried.
- A payout retry after a partial refund reuses the same idempotency key with a different amount (Stripe
  rejects it; an admin must retry by hand).
- A failed refund reported by webhook does not roll back the booking's refund status.
- A lost dispute does not reverse the owner's transfer automatically (admin action needed).
- Deposit holds: re-authorising after 6 days can fail silently if the card was removed.
- Cookie authentication relies on `SameSite=Lax`; there is no CSRF token on API writes.
- Payout readiness checks `payouts_enabled` and `details_submitted` but not `capabilities.transfers`.
- Playwright runs locally (`vrc-web/e2e/run-docker.sh`) but not in CI, because it needs the backend repo.
- Mobile was not run on a physical device or simulator; longer forms open the web app.
