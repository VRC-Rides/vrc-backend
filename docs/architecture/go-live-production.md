# Architect — Production & Go-Live Readiness

This document complements [`GO_LIVE_READINESS.md`](../../GO_LIVE_READINESS.md) (product features) with **security, operations, and reliability** items an architect should verify before production.

## Implemented in codebase (recent)

| Item | Location / behavior |
|------|---------------------|
| **Health probes** | `GET /health/live/` (process up), `GET /health/ready/` (DB connection) |
| **Production SECRET_KEY guard** | `settings.py`: if `DEBUG=False` and default `SECRET_KEY`, startup **raises** |
| **TLS / HSTS (env-gated)** | `SECURE_SSL_REDIRECT`, `SECURE_HSTS_*` — set in production `.env` |
| **CSRF trusted origins** | `CSRF_TRUSTED_ORIGINS` — set to your HTTPS frontend (and admin origin if different) |
| **Frontend access-token refresh** | `VRCRides-Web/src/lib/api.ts`: on **401**, one **`POST /api/auth/refresh/`** then retry (except auth endpoints) |

## Must configure before launch

- [ ] **`DEBUG=False`**, unique **`SECRET_KEY`**, **`ALLOWED_HOSTS`** = real API hostnames.
- [ ] **`CORS_ALLOWED_ORIGINS`** = exact production web origins (comma-separated).
- [ ] **`COOKIE_SECURE=True`**, **`SESSION_COOKIE_SECURE=True`**, **`CSRF_COOKIE_SECURE=True`** when serving over HTTPS.
- [ ] **`COOKIE_DOMAIN`** if API and app share a parent domain (e.g. `.example.com`); align with SameSite policy.
- [ ] **`CSRF_TRUSTED_ORIGINS`** = `https://your-frontend.example.com` (scheme required).
- [ ] **`SECURE_SSL_REDIRECT=True`** when TLS terminates at Django (often **False** if TLS is only at load balancer—then ensure proxy sets `X-Forwarded-Proto`).
- [ ] **`SECURE_HSTS_SECONDS`** (e.g. `31536000`) once you are confident HTTPS is correct everywhere.
- [ ] **`CELERY_TASK_ALWAYS_EAGER=False`** with real Redis for payouts/webhook side-effects that must not block requests.
- [ ] **PostgreSQL**: backups, optional `CONN_MAX_AGE`, TLS to DB in cloud.
- [ ] **Redis**: password / private network in production.
- [ ] **Stripe + Razorpay**: **live** keys, webhook URLs, and signature secrets; run a full payment test in staging mirroring prod.

## Security gaps to treat explicitly

| Risk | Mitigation |
|------|------------|
| **Middleware only checks cookie presence** | A forged `access` cookie name alone does not work without valid JWT, but **role is not enforced in middleware**. Backend **must** enforce permissions on every mutating endpoint (current design). Optional: edge JWT decode + role claim for UX-only redirects. |
| **Vehicle image uploads** | No strict MIME/size validation in API yet — add limits, allowlist extensions, and scan/storage policy before high-traffic launch. |
| **SessionAuthentication in DRF** | Included in defaults; if unused, consider removing to reduce CSRF surface. If kept, ensure CSRF policy matches your SPA. |
| **Rate limiting** | Not global — add throttling (DRF + gateway/WAF) for login, register, payment create, webhooks abuse. |
| **Secrets in repo** | Never commit `.env`; use a secrets manager in production. |

## Media & static assets

- **Today:** `MEDIA_URL` served by Django only when **`DEBUG=True`**.
- **Production:** serve user uploads from **object storage (S3/GCS)** + CDN; Django stores keys/URLs only. Plan migration of existing `media/` files if any.

## Observability

- [ ] Structured **logging** (JSON) + aggregation (CloudWatch, Datadog, etc.).
- [ ] **Error tracking** (Sentry) for backend and frontend.
- [ ] **Uptime** checks on `/health/live/` and `/health/ready/`.
- [ ] **Webhook delivery** monitoring in Stripe/Razorpay dashboards.

## Legal & product (non-code)

- [ ] Privacy policy / terms match data you collect (KYC, payments, location).
- [ ] Host KYC submission flow if hosts must be verified **before** listing (see product checklist in `GO_LIVE_READINESS.md`).

## Staging rehearsal

1. Deploy backend + frontend with **production-like** env (can use test payment keys).
2. Run through: register → login → book → pay → webhook updates booking/payment state.
3. Verify **refresh**: stay on a dashboard past access-token lifetime and trigger an API call (should succeed after silent refresh).

When the checklists in this file and **`GO_LIVE_READINESS.md`** are satisfied for your environment, the stack is **architecturally ready** for a controlled go-live; ongoing hardening (rate limits, WAF, pen test) should follow traffic growth.
