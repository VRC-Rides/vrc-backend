# Stripe test-mode run

One command runs the money journey against **Stripe test mode** for a US owner and a
Canadian owner, using the app's own booking, payment, refund, payout and dispute code.
Automated tests mock Stripe; this run checks the same code against real Stripe responses.

## Safety

- The command refuses to start unless `STRIPE_SECRET_KEY` starts with `sk_test_`. Live
  keys (`sk_live_`), restricted keys and publishable keys are rejected before any Stripe call.
- It never prints keys or client secrets. Run it where the key is already in the environment
  (the backend container reads `.env`); don't paste the key into a terminal.
- It creates clearly labelled test records (`stripe-test-run+<time>-...@example.com`) in the
  database it runs against. Use a dev or staging database, not production.

## Before you start

1. In the Stripe Dashboard (test mode), complete the Connect platform profile.
2. Put the test secret key in `vrc-backend/.env` as `STRIPE_SECRET_KEY=sk_test_...`.
3. Start the stack, rebuilding the image so it has the pinned libraries: `docker compose up -d --build db redis api`.

## Run

```bash
docker compose exec api python manage.py stripe_test_run              # US and CA
docker compose exec api python manage.py stripe_test_run --country CA # one country
docker compose exec api python manage.py stripe_test_run --skip-connect # renter side only
```

`--skip-connect` is for a platform that cannot create connected accounts yet: it runs booking,
3-D Secure, decline and retry, charge and settlement currency, cancellation refund and dispute, and
prints the owner steps as NOT RUN.

The full run also checks `refresh_connect_accounts`, a refund after payout (owner share reversed at
Stripe) and a payout retry that finds a transfer Stripe made but we never heard back about.

## What it does, per country

| Step | How | Pass when |
|------|-----|-----------|
| Onboard | Test connected account with Stripe's test identity and bank (US: routing 110000000; CA: 11000-000) | `transfers` capability active, payouts enabled, owner is payout-ready |
| Book | Instant-book a 2-day rental, 10 days out | Booking awaits payment |
| 3-D Secure | Confirm with `pm_card_threeDSecure2Required` | Intent needs authentication; our payment stays pending (a script can't complete the challenge, so try it in the app with card 4000 0027 6000 3184) |
| Decline | Confirm with `pm_card_chargeDeclined` | Card declined; payment not marked paid |
| Retry | Confirm the same intent with `pm_card_visa` | Payment succeeded, booking confirmed |
| Cancel with refund | Second booking, paid, cancelled by the renter (flexible policy) | Stripe refund succeeded |
| Complete and pay out | First trip completed, payout sent | Transfer created. The line shows the **transfer amount and currency**, the charge currency and the settlement currency |
| Dispute | Third booking paid with `pm_card_createDispute`; our dispute handler runs on Stripe's dispute | Dispute recorded, owner payout held |

The last line prints a summary. The command exits non-zero if any step failed.

## Notes

- Test onboarding creates an account with platform-collected requirements (controller
  settings, no Stripe dashboard) so it can finish without a browser. Real owners use Express
  hosted onboarding; the readiness rules (details submitted, charges and payouts enabled,
  `transfers` capability active) are the same.
- **Platform setting needed.** As of Dec 2026 the VRC Rides test platform refuses to create any
  connected account: Accounts v1 asks for Stripe as the losses collector, while Accounts v2
  accepts only the platform as losses collector for transfer-only owners. Fix it in the Stripe
  Dashboard (Connect > Settings: platform profile and who manages risk / losses), or move owner
  onboarding to Accounts v2. Until then use `--skip-connect`.
- Webhooks are not needed for this run: the script asks Stripe for payment status the same
  way the app does when a webhook is late. To also test webhooks, run
  `stripe listen --forward-to localhost:8000/api/webhooks/stripe/` alongside it.
- Expected transfer currency: Canadian cars are charged in CAD. With a US platform the
  charge settles in USD, so the owner's transfer is in USD at Stripe's rate. The payout line
  shows exactly what Stripe did.
