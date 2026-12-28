# VRC Rides — Production Deployment Runbook

This is the **operational** half of the go-live work. The code-side P0s have been addressed in the repo; the items below require a person (you) to execute.

Status legend: `[ ]` = open, `[x]` = done.

---

## 0. Sanity & secret rotation (do this first)

- [ ] **Rotate the local database password.** An earlier version of this guide quoted it, and it is still in git history (history is not rewritten). Treat it as compromised: pick a new one and update the local `.env` and every environment that reused it.
- [ ] **Confirm `.env` is not in git history** anywhere:
  ```bash
  cd vrc-backend
  git log --all --pretty=format:"%H %s" -- .env
  # expected output: empty
  ```
- [ ] **Generate a new production `SECRET_KEY`**:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(50))"
  ```
  Store it in the secrets manager (next section), not in any file checked into git.

## 1. Choose where to deploy

Pick one host per side. The Dockerfile and docker-compose I wrote are vendor-neutral; below are the shortest paths.

| Component | Recommended | Why |
|---|---|---|
| **Backend + worker + Postgres + Redis** | Fly.io or Render | One vendor for app + managed DB + Redis, low ops overhead, free TLS. |
| **Web** | Vercel | Best-in-class Next.js hosting; previews per PR. |
| **Mobile builds** | EAS Build | Works from Windows; no Mac needed for iOS builds. |
| **Object storage for vehicle images** | AWS S3 or Cloudflare R2 | Cheap, durable. R2 has no egress fees. |

> If you already have AWS / GCP infra, you can absolutely target ECS+RDS+ElastiCache or Cloud Run — the Docker image is portable.

## 2. Stand up infrastructure (Fly + Vercel example)

### 2.1 Fly.io for the backend

- [ ] `flyctl auth login`
- [ ] From `vrc-backend/`, run `flyctl launch --no-deploy` and answer the prompts:
  - region close to your customers (US East, or Toronto for Canada)
  - **no** to "deploy now"
  - Fly will create `fly.toml`; review it before committing
- [ ] Provision managed Postgres: `flyctl postgres create --name vrc-backend-db` (pick the same region)
- [ ] Provision managed Redis (Upstash): `flyctl redis create --name vrc-backend-redis`
- [ ] Attach them to the app:
  ```bash
  flyctl postgres attach vrc-backend-db --app vrc-backend
  flyctl redis attach vrc-backend-redis --app vrc-backend
  ```
- [ ] Scale the **web** process to 2 machines for HA: `flyctl scale count web=2`
- [ ] Run Celery as two more process groups: `worker` (`celery -A vrcrides worker -l info`, scale as needed)
  and `beat` (`celery -A vrcrides beat -l info`). **Run exactly one beat instance**
  (`flyctl scale count beat=1`): two beats send every scheduled job twice. Beat drives payouts, refund
  retries, settlement re-checks, deposit holds, booking expiry and trip completion. `docker-compose.yml`
  shows the same layout (`api`, `worker`, one `beat`).
- [ ] Deploy: `flyctl deploy`
- [ ] Verify health: `curl https://vrc-backend.fly.dev/health/ready/` → `{"status":"ready"}`
- [ ] Verify scheduled jobs (a few minutes after the first deploy):
  `curl https://vrc-backend.fly.dev/health/jobs/` → `{"status":"ok"}`. It returns 503 with the stale job
  names if beat or the workers stop; admins are also emailed (`ADMIN_ALERT_EMAILS`).
- [ ] After the first deploy of this release, run once:
  `flyctl ssh console -C "python manage.py refresh_connect_accounts"`. It re-reads each owner's
  Accounts v2 readiness (recipient `stripe_transfers` and `payouts`, requirements) from Stripe. Beat
  repeats it hourly for owners who are not ready (`CONNECT_REFRESH_SECONDS`, default 3600).
- [ ] Before inviting owners, run `flyctl ssh console -C "python manage.py stripe_connect_check"` against
  a **test** key environment (it refuses live keys) to confirm Stripe accepts owner accounts.

### 2.2 Vercel for the web

- [ ] `vercel login`
- [ ] From `vrc-web/`, run `vercel link`
- [ ] Deploy preview: `vercel`
- [ ] Promote to production once env vars (next section) are set: `vercel --prod`
- [ ] Add your apex domain in Vercel dashboard → DNS

### 2.3 Mobile builds via EAS

- [ ] `npm install -g eas-cli`
- [ ] From `vrc-mobile/`, run `eas login` then `eas init`
- [ ] Apple Developer setup (one-time, $99/yr):
  - enroll at <https://developer.apple.com>
  - register an Apple Pay merchant id matching `EXPO_PUBLIC_STRIPE_MERCHANT_IDENTIFIER` (`merchant.com.vrcrides.app`)
  - create an Apple Pay merchant-capabilities certificate
- [ ] Google Play setup: create a Play Console developer account ($25 one-time)
- [ ] First builds:
  ```bash
  eas build --platform ios     --profile production
  eas build --platform android --profile production
  ```
- [ ] Submit to stores: `eas submit -p ios` / `eas submit -p android`

## 3. Secrets management

**Never** ship a `.env` to a production server. Use the platform's secret store.

### 3.1 Backend secrets (set via `flyctl secrets set`)

```bash
flyctl secrets set \
  SECRET_KEY="<generated above>" \
  DEBUG=False \
  ALLOWED_HOSTS=api.vrcrides.com \
  CORS_ALLOWED_ORIGINS=https://vrcrides.com,https://www.vrcrides.com \
  CSRF_TRUSTED_ORIGINS=https://vrcrides.com,https://www.vrcrides.com \
  COOKIE_SECURE=True \
  COOKIE_SAMESITE=Lax \
  COOKIE_DOMAIN=.vrcrides.com \
  SESSION_COOKIE_SECURE=True \
  CSRF_COOKIE_SECURE=True \
  SECURE_SSL_REDIRECT=True \
  SECURE_HSTS_SECONDS=31536000 \
  SECURE_HSTS_INCLUDE_SUBDOMAINS=True \
  STRIPE_SECRET_KEY=sk_live_... \
  STRIPE_PUBLISHABLE_KEY=pk_live_... \
  STRIPE_WEBHOOK_SECRET=whsec_... \
  STRIPE_CONNECT_WEBHOOK_SECRET=whsec_... \
  STRIPE_ACCOUNTS_WEBHOOK_SECRET=whsec_... \
  RAZORPAY_ENABLED=False \
  CELERY_TASK_ALWAYS_EAGER=False \
  SENTRY_DSN=https://...ingest.sentry.io/... \
  SENTRY_ENVIRONMENT=production \
  PLATFORM_COMMISSION_PERCENT=15 \
  --app vrc-backend
```

### 3.2 Web secrets (Vercel dashboard → Project → Settings → Environment Variables)

Production scope:

| Var | Value |
|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | `https://api.vrcrides.com` |
| `NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY` | `pk_live_...` |
| `NEXT_PUBLIC_SITE_URL` | `https://vrcrides.com` |
| `NEXT_PUBLIC_SENTRY_DSN` | the web Sentry project DSN |
| `NEXT_PUBLIC_SENTRY_ENVIRONMENT` | `production` |

### 3.3 Mobile secrets (EAS Secrets)

```bash
eas secret:create --name EXPO_PUBLIC_API_BASE_URL          --value https://api.vrcrides.com
eas secret:create --name EXPO_PUBLIC_STRIPE_PUBLISHABLE_KEY --value pk_live_...
eas secret:create --name EXPO_PUBLIC_STRIPE_MERCHANT_IDENTIFIER --value merchant.com.vrcrides.app
eas secret:create --name EXPO_PUBLIC_SENTRY_DSN            --value https://...ingest.sentry.io/...
eas secret:create --name EXPO_PUBLIC_SENTRY_ENVIRONMENT    --value production
```

## 4. Database migrations

- [ ] Apply migrations to production DB on first deploy:
  ```bash
  flyctl ssh console -C "python manage.py migrate" --app vrc-backend
  ```
- [ ] Create the initial admin user:
  ```bash
  flyctl ssh console -C "python manage.py createsuperuser" --app vrc-backend
  ```
- [ ] **Do NOT** run `seed_demo_data` in production. It's now guarded — it will refuse to run unless `ALLOW_DEMO_SEED=yes`. Leave it unset on prod.

## 5. Payment gateway configuration

### 5.1 Stripe

- [ ] In Stripe dashboard, **switch to live mode**.
- [ ] **Connect platform profile (live mode)**: dashboard → Settings → Connect → complete the platform
  profile for live mode (it is separate from test mode and from each sandbox): business model
  "marketplace", the platform **collects fees and is responsible for losses** (owners are Express,
  Accounts v2 recipients), US and Canada. Stripe may review this before live owner accounts work.
- [ ] **Event destination 1, platform events (snapshot)**: dashboard → Developers → Webhooks → add `https://api.vrcrides.com/api/webhooks/stripe/` with events:
  - `payment_intent.amount_capturable_updated` (card held: the booking waits for approval)
  - `payment_intent.succeeded`
  - `payment_intent.canceled` (a card hold dropped by the bank frees the dates)
  - `payment_intent.payment_failed`
  - `charge.failed`
  - `charge.updated` *(required: delivers the settlement currency used for payouts)*
  - `charge.dispute.created`, `charge.dispute.updated`, `charge.dispute.closed`
  - `refund.created`, `refund.updated`, `refund.failed`, `charge.refund.updated` *(records refunds made in the Stripe dashboard and reverses the owner share once)*
- [ ] Copy its **signing secret** (`whsec_…`) into `STRIPE_WEBHOOK_SECRET`.
- [ ] **Event destination 2, connected accounts (snapshot)**, same URL `/api/webhooks/stripe/`, events
  from connected accounts: `account.updated` (we re-read the account from Stripe; the payload is not
  trusted) and `payout.failed`. Signing secret → `STRIPE_CONNECT_WEBHOOK_SECRET`.
- [ ] **Event destination 3, Accounts v2 (thin events)**: add `https://api.vrcrides.com/api/webhooks/stripe/accounts/`
  with payload style **thin**, events `v2.core.account.updated`,
  `v2.core.account[configuration.recipient].capability_status_updated`,
  `v2.core.account[configuration.recipient].updated`, `v2.core.account[requirements].updated` and
  `v2.core.account_link.returned`. Its signing secret is separate → `STRIPE_ACCOUNTS_WEBHOOK_SECRET`.
  These events only point at the account; the app re-reads it from Stripe.
- [ ] **Test in staging first** with Stripe CLI:
  ```bash
  stripe listen --forward-to https://staging.api.vrcrides.com/api/webhooks/stripe/
  stripe trigger payment_intent.succeeded
  stripe trigger account.updated
  # Accounts v2 thin events (separate destination and secret):
  stripe listen --thin-events 'v2.core.account*' --forward-thin-to https://staging.api.vrcrides.com/api/webhooks/stripe/accounts/
  ```

## 6. DNS, TLS, CORS

- [ ] Apex: `vrcrides.com` → Vercel
- [ ] `www.vrcrides.com` → Vercel
- [ ] `api.vrcrides.com` → Fly (`A` record from the Fly app)
- [ ] TLS: automatic on both providers.
- [ ] CORS and CSRF: set `CORS_ALLOWED_ORIGINS=https://vrcrides.com,https://www.vrcrides.com`.
  `CSRF_TRUSTED_ORIGINS` defaults to the same list (add more only if needed). Cookie-authenticated
  writes need an `X-CSRFToken` header: the web app fetches it from `GET /api/auth/csrf/`. Mobile
  (Bearer token) and Stripe webhooks are not affected.
- [ ] After DNS is live, confirm cookie handshake:
  ```bash
  curl -i https://vrcrides.com   # should set no cookies on first hit
  # log in via the UI, then:
  curl -i https://api.vrcrides.com/api/auth/me/ -H "Cookie: access=..."
  ```

## 7. Observability

- [ ] Create three Sentry projects: `vrc-backend`, `vrc-web`, `vrc-mobile`.
- [ ] Paste the DSNs into the env vars above: web `NEXT_PUBLIC_SENTRY_DSN` (and `SENTRY_DSN` for the
  server side), mobile `EXPO_PUBLIC_SENTRY_DSN`. Reporting is off when no DSN is set. Events are scrubbed
  of licence, insurance, identity and payment data, headers, cookies and query strings.
- [ ] In each Sentry project, set up alerting:
  - **Backend**: alert on any new unresolved issue + on > 10 errors/min.
  - **Web**: alert on JS errors that block payment flow.
  - **Mobile**: alert on iOS / Android crashes.
- [ ] Set up uptime monitoring (any service, e.g. Better Stack / Pingdom):
  - `GET https://api.vrcrides.com/health/ready/` every 1 min
  - `GET https://api.vrcrides.com/health/jobs/` every 5 min (503 = scheduled jobs stopped)
  - `GET https://vrcrides.com/` every 5 min
- [ ] Stripe dashboard: subscribe to webhook-delivery-failure emails.

## 8. File storage (photos and private documents)

Local disk is the default and is fine for development only. For staging/production set
`STORAGE_BACKEND=s3` (any S3-compatible service):

- [ ] Two buckets: **public** (`S3_PUBLIC_BUCKET`, public-read bucket policy, for car and sale photos) and
      **private** (`S3_PRIVATE_BUCKET`, block all public access, versioning on). Private objects are written
      with server-side encryption (AES256, or KMS with `S3_PRIVATE_KMS_KEY_ID`).
- [ ] `S3_REGION`, optional `S3_ENDPOINT_URL` (R2/MinIO), credentials via `AWS_ACCESS_KEY_ID` /
      `AWS_SECRET_ACCESS_KEY` or an instance role. `S3_SIGNED_URL_SECONDS` (default 300) sets how long a
      private download link works; the API hands one out only after its permission check.
- [ ] Private bucket CORS: allow GET from the web origin (downloads follow a redirect to the bucket).
- [ ] Move existing files: `python manage.py move_files_to_storage --dry-run`, then without `--dry-run`.
      It copies (never deletes) and can be re-run; delete the local copies once checked.
- [ ] Retention: `PRIVATE_FILE_RETENTION_DAYS` (0 = off, the default) deletes trip/claim photos and renter
      insurance proofs that many days after a trip closes with nothing open. Decide the period first;
      `python manage.py purge_private_files --dry-run` shows what would go.
- Uploaded photos are resized (car/sale photos max 2048 px) and stripped of all metadata, including GPS.

## 9. Backups

- [ ] Verify Fly Postgres is taking **automated snapshots** (it does by default; check retention).
- [ ] Once a month, **practice restore**: `flyctl postgres backups restore`. If you can't restore, you don't have backups.
- [ ] S3: enable versioning on the vehicle-images bucket.

## 10. Staging rehearsal

Set up the private staging stack first: `deploy/staging/CHECKLIST.md` (one VM, Docker Compose,
test keys only, password-protected web, API gated by `STAGING_ACCESS_KEY`, nightly backups with a
restore test).

Before opening the floodgates, walk through this in staging with **real test gateway keys**:

1. Register a new customer.
2. Register a new host with an org name.
3. As the host: submit KYC (host KYC page).
4. As an admin: approve the KYC.
5. As the host: hit **Payouts** → **Set up payouts** → complete Stripe Express onboarding → on return the page refreshes from Stripe and should show **Ready** (or **In progress** while Stripe reviews).
6. As the host: create a vehicle, upload an image.
7. As the customer: browse → vehicle detail → request booking → confirm → Stripe Payment Sheet with test card `4242 4242 4242 4242`.
8. Verify booking moves to `confirmed` once the webhook arrives (within seconds).
9. Issue a partial refund from `/api/payments/{id}/refund/`.
10. Repeat #6–8 with a Canadian owner and car (CAD pricing, payout to a Canadian account).

If any step fails, do not promote.

## 11. Soft launch

- [ ] Whitelist 5–10 friendly customers + 1–2 hosts.
- [ ] Watch Sentry + Stripe dashboards daily for 1 week.
- [ ] Address any P1 issue from `QA-Review.md` that blocks a real user.
- [ ] Open public sign-ups only after a successful 7-day window with zero P0 regressions.

## 12. Rollback plan

- **Backend**: `flyctl releases list --app vrc-backend` → `flyctl deploy --image <prior image sha>`.
- **Web**: Vercel dashboard → Deployments → Promote a known-good deployment.
- **Mobile**: cannot roll back a shipped store binary. Push an emergency over-the-air JS update via EAS Update if the bug is JS-only. If native, ship a new version and use Apple/Google's expedited review processes.

---

## What's still on you after this runbook

- Legal review of Privacy + Terms (drafts shipped; counsel must sign off).
- Customer support workflow (help-desk tool, response SLA, refund authority matrix).
- Content moderation policy for vehicle listings.
- Data-subject-rights process (CCPA / PIPEDA): in-app delete and "download my data" exist; decide response times and the retention period (`PRIVATE_FILE_RETENTION_DAYS`).
- Tax registration (US sales tax; Canadian GST/HST/PST) — talk to your accountant.

Tick boxes as you go. The first deploy is the hardest; subsequent ones are `git push` + `flyctl deploy`.
