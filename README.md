# VRCRides-Backend

Production-ready backend foundation for a multi-country (US + India) fleet-capable vehicle marketplace.

**Extended docs:** [docs/README.md](docs/README.md) — architecture (with diagrams), API surfaces, stack/runtime, and API design principles. Frontend companion docs live in the **VRCRides-Web** repo under `docs/`.

## Architecture Overview

- Django + DRF modular apps (`accounts`, `organizations`, `assets`, `bookings`, `payments`, etc.)
- Custom `accounts.User` (UUID PK, email login, role + country fields)
- PostgreSQL primary database
- JWT authentication (`/api/token/`, `/api/token/refresh/`)
- Organization-based ownership and host-staff access model
- Multi-gateway payment design:
  - Stripe Connect for US flow
  - Razorpay for India flow
- Async payout processing with Celery
- Webhook-driven payment finalization with replay protection

## Prerequisites

- Python 3.13+
- PostgreSQL running and accessible
- Redis running locally (for Celery broker/backend)

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
```

Create superuser:

```bash
python manage.py createsuperuser
```

## Environment Variables

Configure in `.env`:

- `SECRET_KEY`
- `DEBUG`
- `DB_NAME`
- `DB_USER`
- `DB_PASSWORD`
- `DB_HOST`
- `DB_PORT`
- `PLATFORM_COMMISSION_PERCENT`
- `STRIPE_SECRET_KEY`
- `STRIPE_WEBHOOK_SECRET`
- `RAZORPAY_KEY_ID`
- `RAZORPAY_KEY_SECRET`
- `RAZORPAY_ACCOUNT_NUMBER`
- `RAZORPAY_WEBHOOK_SECRET`
- `CELERY_BROKER_URL`
- `CELERY_RESULT_BACKEND`
- `CELERY_TASK_ALWAYS_EAGER`
- `COOKIE_SECURE`
- `COOKIE_SAMESITE`
- `COOKIE_DOMAIN` (optional)
- `ACCESS_COOKIE_NAME` (default `access`)
- `REFRESH_COOKIE_NAME` (default `refresh`)
- `CORS_ALLOWED_ORIGINS` (comma-separated)

For true async:

```dotenv
CELERY_TASK_ALWAYS_EAGER=False
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/0
```

## One-command Workflow (Makefile)

```bash
make dev          # run Django server
make worker       # run Celery worker
make test         # run full test suite
make test-payments
make test-bookings
make coverage     # run tests with coverage report
make migrate
make makemigrations
make check
make seed-demo
```

## Run Services Manually

API server:

```bash
source .venv/bin/activate
python manage.py runserver
```

Celery worker (separate terminal):

```bash
source .venv/bin/activate
celery -A vrcrides worker -l info --without-heartbeat --pool=solo
```

> `--without-heartbeat --pool=solo` is used to avoid environment-specific heartbeat/loadavg issues in this setup.

## Auth

Cookie-based auth endpoints:

- `POST /api/auth/login/`
- `POST /api/auth/refresh/`
- `POST /api/auth/logout/`
- `GET /api/auth/me/`

SimpleJWT endpoints also remain available:

- `POST /api/token/`
- `POST /api/token/refresh/`

`/api/auth/login/` sets httpOnly cookies:

- `access` (short-lived)
- `refresh` (long-lived)

## Next.js Frontend Integration

Use `credentials: "include"` on all auth-protected requests.

```ts
// login
await fetch("http://127.0.0.1:8000/api/auth/login/", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  credentials: "include",
  body: JSON.stringify({ email, password }),
});

// me
const me = await fetch("http://127.0.0.1:8000/api/auth/me/", {
  method: "GET",
  credentials: "include",
});

// refresh
await fetch("http://127.0.0.1:8000/api/auth/refresh/", {
  method: "POST",
  credentials: "include",
});

// logout
await fetch("http://127.0.0.1:8000/api/auth/logout/", {
  method: "POST",
  credentials: "include",
});
```

## CSRF Strategy (Production)

This backend uses httpOnly JWT cookies for browser auth. For production browser traffic, apply CSRF protection strategy for unsafe requests (`POST/PUT/PATCH/DELETE`):

- Keep `COOKIE_SAMESITE=Lax` or stricter for same-site flows.
- Restrict `CORS_ALLOWED_ORIGINS` to trusted frontend domains only.
- Require HTTPS in production (`COOKIE_SECURE=True`).
- Optionally add explicit CSRF token flow for high-risk endpoints if you need cross-site cookie usage.

Recommended production cookie settings:

```dotenv
DEBUG=False
COOKIE_SECURE=True
COOKIE_SAMESITE=Lax
```

## Payments

### Core Payment Endpoints

- `POST /api/payments/` (create payment for booking)
  - supports `Idempotency-Key` header
- `GET /api/payments/{id}/status/`
- `POST /api/payments/{id}/refund/`

### Webhook Endpoints

- `POST /api/webhooks/stripe/`
- `POST /api/webhooks/razorpay/`

### Payment Safety Features

- Booking duplicate charge guard
- Refund upper-bound validation
- Webhook replay dedup (`PaymentWebhookEvent`)
- Role-scoped payment visibility:
  - admin: all
  - customer: own
  - host_staff: own organizations

## Testing and QA

Tests need Postgres (never SQLite). Stripe is always mocked; no keys are needed.

```bash
python manage.py test --noinput                 # full suite
python manage.py makemigrations --check --dry-run
python manage.py test bookings.tests_e2e        # end-to-end API journeys
```

`bookings/tests_e2e.py` walks the whole marketplace through the API: list a 1977 car, approve the
owner, rent, pay, complete and pay out 24h later; every cancellation policy window; one account as
both owner and renter; a Canadian car in CAD; selling a car with a counter-offer.

Browser tests (Playwright) live in vrc-web (`e2e/run-docker.sh`). They start this API with
`python manage.py e2e_server 0.0.0.0:8000`, which needs `DEBUG=True` and `E2E_FAKE_STRIPE=1` and
replaces Stripe with an in-process fake. Never use it outside local testing.

## Demo Seed Data

```bash
DEBUG=True python manage.py seed_demo_data      # or ALLOW_DEMO_SEED=yes when DEBUG is off
```

All demo logins use the password `Demo@1977`:

- `admin@example.com`: admin
- `owner@example.com`: Boise, ID; 1977 Chevrolet Corvette Stingray ($250/day, flexible, instant
  book) and 1977 Cadillac DeVille Coupe ($210/day, flexible, request to book; also for sale at $14,900)
- `owner.ca@example.com`: Toronto, ON; 1979 Mercury Cougar (CA$300/day) and a 1978 Pontiac
  Firebird for sale (CA$29,500)
- `renter@example.com`: approved driver's licence, ready to book

Payout accounts in the seed are fake (`acct_demo_*`); they never reach Stripe.

## CI Pipeline

`.github/workflows/ci.yml` runs on push and pull request: lint, `manage.py check`,
`makemigrations --check`, the full test suite on Postgres, and a coverage gate on `payments`.

### Webhook Signature Test Vectors Included

- Stripe webhook success path test vector (signed payload handling)
- Razorpay webhook success path test vector (HMAC SHA256)
- Invalid signature rejection tests
- Duplicate event replay tests

## Operational Notes

- Ensure each organization has `OrganizationPaymentSettings` configured.
- For Stripe payouts, set connected account IDs in org payment settings.
- For Razorpay payouts, set payout account mapping in org payment settings.
- Webhooks should be configured in gateway dashboards to point to this backend.

## Branch Protection Checklist

Recommended GitHub branch protection rules for `main`:

- Require pull request before merging
- Require approvals (minimum 1 or 2)
- Dismiss stale approvals on new commits
- Require status checks to pass before merging:
  - `lint-check`
  - `tests`
  - `coverage`
- Require branches to be up to date before merging
- Restrict who can push directly to `main`
- Require conversation resolution before merge

## Next Recommended Hardening

- Add integration tests for async payout completion lifecycle
- Add stricter DB constraints to phase out legacy nullable payment fields after backfill
- Add Codecov/Sonar integration for long-term coverage trends
