# Private staging: one-page checklist

One Linux VM (2 vCPU, 4 GB RAM, 40 GB disk is enough) with Docker. Everything here uses
**test keys only**. Nothing in this folder creates accounts, buys anything or deploys by itself.

## Before you start (needs you)
- [ ] A VM with Docker and two DNS names pointing at it, e.g. `staging.example.com` (web) and
      `api.staging.example.com` (API). Ports 80 and 443 open.
- [ ] Stripe **test-mode** keys (`sk_test_`, `pk_test_`) and three test-mode webhook secrets.
- [ ] A sandbox mail inbox (SMTP), so test emails never reach real people.
- [ ] Optional: S3-compatible buckets (one public, one private), a Mapbox token, an Expo project.

## Set up (about 30 minutes)
1. Check out `vrc-backend` and `vrc-web` side by side on the VM.
2. `cd vrc-backend/deploy/staging`
3. `cp stack.env.example .env` and `cp backend.env.example backend.env`; fill in both
   (never commit them; they are gitignored).
   - `DB_PASSWORD`, `SECRET_KEY`, `STAGING_ACCESS_KEY`: long random values (`openssl rand -base64 32`).
   - `STAGING_BASIC_HASH`: `docker run --rm caddy:2-alpine caddy hash-password` (web password prompt).
   - Use the same `STAGING_ACCESS_KEY` in both files.
   - `VISITOR_FORWARD_SECRET` in `.env`: `openssl rand -base64 48`. The web server and the API both get it,
     so pages the web server renders are rate-limited per visitor, not as one shared address.
4. `docker compose -f docker-compose.staging.yml up -d --build`
   (the one-shot `migrate` service applies migrations; api, worker and beat wait for it).
5. Create an admin: `docker compose -f docker-compose.staging.yml run --rm api python manage.py createsuperuser`
6. Optional demo data: `... run --rm -e ALLOW_DEMO_SEED=yes api python manage.py seed_demo_data`
7. Optional map positions for existing cars: `... run --rm api python manage.py geocode_vehicles`
8. Stripe test-mode dashboard: add the three webhook endpoints from DEPLOYMENT.md
   (`https://api.staging.example.com/api/webhooks/stripe/`, `.../stripe/connect/...`, `.../stripe/accounts/`).

## Check it is private and safe
- [ ] `https://staging.example.com` asks for the password and shows the **TEST** banner.
- [ ] `curl -I https://api.staging.example.com/api/vehicles/` returns **404** (no access key).
- [ ] `curl -I https://staging.example.com/robots.txt` (with the password) shows `Disallow: /`;
      every response has `X-Robots-Tag: noindex, nofollow`.
- [ ] The API refuses to start with a live Stripe key, without `STAGING_ACCESS_KEY` or with
      `DEBUG=True` (`docker compose logs api` shows why).
- [ ] Rate limits count visitors: 45 different search pages opened at once from one browser all load;
      `curl -H "X-VRC-Visitor-IP: 192.0.2.1" ...` without the key is ignored (the API still limits your address).
- [ ] `docker compose ps beat` shows **exactly one** beat container; `/health/jobs/` returns 200.

## Releases
- `git pull` in both repos, then `docker compose -f docker-compose.staging.yml up -d --build`.
  Migrations run first, every time. Never `--scale beat=...`.

## Backups and restore test
- The `backup` service dumps the database every night to the `backups` volume and keeps 14 days.
  Set `BACKUP_S3_URI` (and install the aws CLI in that container) to keep a copy off the VM.
- Restore test, monthly and after every schema-heavy release:
  `docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/backup.sh`
  then `docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/restore-test.sh`
  → must end with `RESTORE TEST PASSED` (restores into a scratch database and compares row counts).
- Uploaded files: local volumes `media` and `private_media` (back them up with the VM snapshot),
  or S3 buckets (enable versioning on the private bucket).

## Mobile staging build
- `eas build --profile staging` in `vrc-mobile` with `EXPO_PUBLIC_API_BASE_URL=https://api.staging.example.com`
  and the same `EXPO_PUBLIC_STAGING_KEY`. Internal distribution only.
