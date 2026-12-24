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

1. In the Stripe Dashboard (test mode, the same sandbox as the key), complete the Connect platform
   profile and set the platform as responsible for losses.
2. Put the test secret key in `vrc-backend/.env` as `STRIPE_SECRET_KEY=sk_test_...`.
3. Start the stack, rebuilding the image so it has the pinned libraries: `docker compose up -d --build db redis api`.
4. Check that Stripe accepts owner accounts (creates one labelled US and one CA account, then closes them):
   `docker compose exec api python manage.py stripe_connect_check`. It prints `US: OK` / `CA: OK`, or
   `REFUSED code=... request_id=...` with Stripe's message. Use the full run only when both are OK.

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

**Owner onboarding needs a person.** Owner accounts use the Express dashboard, so Stripe collects the
owner's details on its hosted page; the API cannot fill them in. The run creates each owner through the
app's own onboarding code, prints the hosted link (`[US] Owner onboarding link ...`), and waits up to
`--onboard-wait` seconds (default 900) while re-reading the account from Stripe. Open the link and use
Stripe's test data: phone code `000 000`, SSN/SIN `000-00-0000` / `000 000 000`, date of birth
1901-01-01, address line `address_full_match`, bank routing `110000000` (US) or transit/institution
`11000-000` (CA), account `000123456789`.

## What it does, per country

| Step | How | Pass when |
|------|-----|-----------|
| Onboard | The app's onboarding: Accounts v2 owner account + v2 account link, completed by a person with Stripe test data | recipient `stripe_transfers` and `payouts` active, nothing due from the owner: payout-ready |
| Book | Instant-book a 2-day rental, 10 days out | Booking awaits payment |
| 3-D Secure | Confirm with `pm_card_threeDSecure2Required` | Intent needs authentication; our payment stays pending (a script can't complete the challenge, so try it in the app with card 4000 0027 6000 3184) |
| Decline | Confirm with `pm_card_chargeDeclined` | Card declined; payment not marked paid |
| Retry | Confirm the same intent with `pm_card_visa` | Payment succeeded, booking confirmed |
| Cancel with refund | Second booking, paid, cancelled by the renter (flexible policy) | Stripe refund succeeded |
| Complete and pay out | First trip completed, payout sent | Transfer created. The line shows the **transfer amount and currency**, the charge currency and the settlement currency |
| Dispute | Third booking paid with `pm_card_createDispute`; our dispute handler runs on Stripe's dispute | Dispute recorded, owner payout held |

The last line prints a summary. The command exits non-zero if any step failed.

## Notes

- Owner accounts are Accounts v2: Express dashboard, the platform collects fees and carries losses,
  recipient configuration requesting `stripe_balance.stripe_transfers`. Readiness is read from the
  recipient capabilities (`stripe_transfers`, `payouts`) and the requirements; unknown means not ready.
- **Platform refusal (Dec 2026).** The VRC Rides test platform refuses owner accounts with
  `account_creation_losses_collector_unavailable` ("Set `defaults.responsibilities.losses_collector`
  to `stripe`"). We keep the platform as losses collector by design. Until Stripe accepts it, run
  `stripe_connect_check` to see the current answer and use `--skip-connect`.
- Webhooks are not needed for this run: the script asks Stripe for payment status the same
  way the app does when a webhook is late. To also test webhooks, run
  `stripe listen --forward-to localhost:8000/api/webhooks/stripe/` alongside it.
- Expected transfer currency: Canadian cars are charged in CAD. With a US platform the
  charge settles in USD, so the owner's transfer is in USD at Stripe's rate. The payout line
  shows exactly what Stripe did.
