# QA site (staging environment): one-page checklist

One Linux VM (2 vCPU, 4 GB RAM, 40 GB disk is enough) with Docker. Everything here uses
**test keys only**. Nothing in this folder creates accounts, buys anything or deploys by itself.

## Before you start (needs you)
- [ ] A VM with Docker and two DNS names pointing at it, e.g. `qa.example.com` (web) and
      `api.qa.example.com` (API). Ports 80 and 443 open.
- [ ] Stripe **test-mode** keys (`sk_test_`, `pk_test_`) and three test-mode webhook secrets.
- [ ] A sandbox mail inbox (SMTP), so test emails never reach real people.
- [ ] Optional: S3-compatible buckets (one public, one private), a Mapbox token, an Expo project.

## Set up (about 30 minutes)
1. Check out `vrc-backend` and `vrc-web` side by side on the VM.
2. `cd vrc-backend/deploy/staging`
3. `cp stack.env.example .env` and `cp backend.env.example backend.env`; fill in both
   (never commit them; they are gitignored).
   - `DB_PASSWORD`, `SECRET_KEY`: long random values (`openssl rand -base64 32`). `STAGING_ACCESS_KEY`
     stays empty: QA sites are open to everyone.
   - `STAGING_BASIC_HASH`: `docker run --rm caddy:2-alpine caddy hash-password` (test mailbox password, if Mailpit is added).
     The hash contains `$` signs: write it in single quotes, `STAGING_BASIC_HASH='$2a$14$...'`, or Docker
     Compose reads the `$` parts as variables and the password never matches.
   - Use the same `STAGING_ACCESS_KEY` in both files.
   - `VISITOR_FORWARD_SECRET` in `.env`: `openssl rand -base64 48`. The web server and the API both get it,
     so pages the web server renders are rate-limited per visitor, not as one shared address.
4. `docker compose -f docker-compose.staging.yml up -d --build`
   (the one-shot `migrate` service applies migrations; api, worker and beat wait for it). The web server
   renders pages by calling `https://<API_DOMAIN>` from inside the VM, so the VM must reach its own public
   name (normal on cloud VMs; check with
   `docker compose -f docker-compose.staging.yml exec web node -e "fetch('https://<API_DOMAIN>/health/live/').then(r=>console.log(r.status))"`, which prints 200).
5. Create an admin: `docker compose -f docker-compose.staging.yml run --rm api python manage.py createsuperuser`
6. Optional demo data: `... run --rm -e ALLOW_DEMO_SEED=yes api python manage.py seed_demo_data`
7. Optional map positions for existing cars: `... run --rm api python manage.py geocode_vehicles`
8. Stripe test-mode webhooks (three, see DEPLOYMENT.md): platform and connected-account events both go to
   `https://api.qa.example.com/api/webhooks/stripe/`, Accounts v2 thin events to `.../stripe/accounts/`.
   On AWS, `deploy/aws/up.sh` makes all three with the test key and stores their secrets.

## Check it is open and safe
- [ ] `https://qa.example.com` opens without a password and shows the **QA** banner.
- [ ] `curl -I https://api.qa.example.com/api/vehicles/` returns **200**; `/api/auth/me/` returns **401**.
- [ ] `curl -I https://qa.example.com/robots.txt` shows `Disallow: /`;
      every response has `X-Robots-Tag: noindex, nofollow`.
- [ ] The API refuses to start with a live Stripe key, without `STAGING_ACCESS_KEY` or with
      `DEBUG=True` (`docker compose logs api` shows why).
- [ ] Rate limits count visitors: 45 different search pages opened at once from one browser all load;
      `curl -H "X-VRC-Visitor-IP: 192.0.2.1" ...` without the key is ignored (the API still limits your address).
- [ ] `docker compose ps beat` shows **exactly one** beat container; `/health/jobs/` returns 200.

## Releases
- `git pull` in both repos, then `docker compose -f docker-compose.staging.yml up -d --build`.
  Migrations run first, every time. Never `--scale beat=...`.

## Updates and rolling back
Before every update, take a backup (`docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/backup.sh`)
and note the commits running now (`git -C ../.. rev-parse --short HEAD`, same for vrc-web).
- Update: `git pull` in both repos, then `docker compose -f docker-compose.staging.yml up -d --build`.
  Migrations run by themselves (the `migrate` service). Then run any one-off command the update needs:
  - the update that adds photo sizes (migrations `assets.0009` and `marketplace.0003`) needs
    `docker compose -f docker-compose.staging.yml exec api python manage.py make_photo_versions` once;
    until then pages show the full-size photos. Running it again is harmless.
- Roll back:
  1. See which migrations the update added:
     `git -C ../.. diff --name-only <previous commit> HEAD -- '*/migrations/*'`.
  2. If there are any, undo them **while the new code is still running**, one app at a time, naming the last
     migration the old code has, for example
     `docker compose -f docker-compose.staging.yml exec api python manage.py migrate assets 0008`.
     (The old code cannot do this: it does not know the new migrations.)
  3. `git checkout <previous commit>` in both repos, then `docker compose -f docker-compose.staging.yml up -d --build`.
  4. If step 2 fails (a migration that cannot be undone), restore the backup taken before the update (below)
     instead; anything saved since the update is lost.
  Then check the site as in "Check it is open and safe".

## Restoring the live database (after data loss)
1. `docker compose -f docker-compose.staging.yml stop api worker beat web`
2. `docker compose -f docker-compose.staging.yml exec backup ls -lt /backups` and pick the dump.
3. `docker compose -f docker-compose.staging.yml exec backup sh -c 'pg_restore --clean --if-exists --no-owner --no-privileges --single-transaction -d "$PGDATABASE" /backups/<file>.dump'`
4. `docker compose -f docker-compose.staging.yml start api worker beat web`
Uploaded photos and documents are not in the dump: restore the `media` and `private_media` volumes from the VM snapshot.

## Backups and restore test
- The `backup` service dumps the database every night to the `backups` volume and keeps 14 days.
  Set `BACKUP_S3_URI` (and install the aws CLI in that container) to keep a copy off the VM.
- Restore test, monthly and after every schema-heavy release:
  `docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/backup.sh`
  then `docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/restore-test.sh`
  → must end with `RESTORE TEST PASSED` (restores into a scratch database and compares row counts).
- Uploaded files: local volumes `media` and `private_media` (back them up with the VM snapshot),
  or S3 buckets (enable versioning on the private bucket).

## On AWS
To run this on AWS in its own VRC Rides account, see `deploy/aws/README.md` (scripts do the setup above).

## Mobile staging build
- `eas build --profile staging` in `vrc-mobile` with `EXPO_PUBLIC_API_BASE_URL=https://api.qa.example.com`
  and the same `EXPO_PUBLIC_STAGING_KEY`. Internal distribution only.
