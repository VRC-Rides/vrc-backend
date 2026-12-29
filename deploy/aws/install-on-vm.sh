#!/bin/bash
# Runs ON the test VM (sent by up.sh through SSM). Safe to run again:
#   - the code comes from the source bucket (no GitHub key on the VM);
#   - passwords, database and data are made once and then kept;
#   - Stripe and map keys are copied from SSM on EVERY run, so keys added later are applied.
set -euo pipefail
REGION="${REGION:?}"; WEB_DOMAIN="${WEB_DOMAIN:?}"; API_DOMAIN="${API_DOMAIN:?}"; SRC="${SRC:?}"
ROOT="${ROOT:-/opt/vrcrides}"
BOOTSTRAP_FLAG="${BOOTSTRAP_FLAG:-/var/lib/vrcrides-bootstrap-done}"
P=/vrcrides/staging
param() { aws ssm get-parameter --region "$REGION" --with-decryption --name "$P/$1" --query Parameter.Value --output text 2>/dev/null || true; }
put_secret() { aws ssm put-parameter --region "$REGION" --type SecureString --overwrite --name "$P/$1" --value "$2" >/dev/null; }
rand() { openssl rand -base64 "$1" | tr -d '\r\n/+=' ; }
# set_line FILE KEY VALUE: replace KEY=... in FILE, or add it. The value is passed through the
# environment, so no character in it is treated specially.
set_line() {
  local tmp; tmp="$(mktemp)"
  K="$2" V="$3" awk 'BEGIN{k=ENVIRON["K"]; v=ENVIRON["V"]; done=0}
    index($0, k"=")==1 {print k"="v; done=1; next} {print}
    END{if(!done) print k"="v}' "$1" > "$tmp"
  cat "$tmp" > "$1"; rm -f "$tmp"
}

until [ -f "$BOOTSTRAP_FLAG" ]; do sleep 5; done
mkdir -p "$ROOT" && cd "$ROOT"

# The code of both repos from the source bucket. Settings files made on this VM are carried over.
for repo in vrc-backend vrc-web; do
  new="$ROOT/.new-$repo"; old="$ROOT/.old-$repo"
  rm -rf -- "${new:?}" "${old:?}"; mkdir -p "$new"
  aws s3 cp "$SRC/$repo.tar.gz" "$ROOT/$repo.tar.gz" --only-show-errors \
    || { echo "No code for $repo in $SRC (run its staging-source workflow)." >&2; exit 1; }
  tar -xzf "$ROOT/$repo.tar.gz" -C "$new"
  # git reads only the first block, so gunzip may end on a closed pipe: not an error here.
  commit="$( (gunzip -c "$ROOT/$repo.tar.gz" 2>/dev/null || true) | git get-tar-commit-id 2>/dev/null || true)"
  echo "$repo at ${commit:-unknown}"
  if [ -d "$ROOT/$repo" ]; then
    for f in deploy/staging/.env deploy/staging/backend.env; do
      if [ -f "$ROOT/$repo/$f" ]; then cp -p "$ROOT/$repo/$f" "$new/$f"; fi
    done
    mv "$ROOT/$repo" "$old"
  fi
  mv "$new" "$ROOT/$repo"; rm -rf -- "${old:?}"
done

cd "$ROOT/vrc-backend/deploy/staging"

# First install only: passwords and secrets. Never regenerated (the database keeps its password).
if [ ! -f .env ]; then
  # web-password is the test mailbox's password (the website itself is open).
  web_password="$(param web-password)"; [ -n "$web_password" ] || { web_password="$(rand 18)"; put_secret web-password "$web_password"; }
  hash="$(docker run --rm caddy:2-alpine caddy hash-password --plaintext "$web_password")"
  cp stack.env.example .env
  set_line .env WEB_DOMAIN "$WEB_DOMAIN"
  set_line .env API_DOMAIN "$API_DOMAIN"
  set_line .env DB_PASSWORD "$(rand 32)"
  set_line .env VISITOR_FORWARD_SECRET "$(rand 48)"
  set_line .env STAGING_BASIC_HASH "'$hash'"
  set_line .env WEB_DIR "$ROOT/vrc-web"
  chmod 600 .env
fi
if [ ! -f backend.env ]; then
  sed -e "s|qa\.example\.com|${WEB_DOMAIN}|g" -e "s|api\.${WEB_DOMAIN}|${API_DOMAIN}|g" \
      backend.env.example > backend.env
  set_line backend.env SECRET_KEY "$(rand 48)"
  set_line backend.env EMAIL_HOST mailpit
  set_line backend.env EMAIL_PORT 1025
  set_line backend.env EMAIL_USE_TLS False
  set_line backend.env EMAIL_USE_SSL False
  chmod 600 backend.env
fi

# Every run: the addresses and site rules, so a change (new names, open site) reaches a VM installed earlier.
# Passwords, keys and data above are kept.
set_line .env WEB_DOMAIN "$WEB_DOMAIN"
set_line .env API_DOMAIN "$API_DOMAIN"
set_line backend.env ALLOWED_HOSTS "$API_DOMAIN"
set_line backend.env CORS_ALLOWED_ORIGINS "https://$WEB_DOMAIN"
set_line backend.env FRONTEND_BASE_URL "https://$WEB_DOMAIN"
# Photos (media) are served by the API: emails link car photos there.
set_line backend.env PUBLIC_API_URL "https://$API_DOMAIN"
set_line backend.env COOKIE_DOMAIN ".$WEB_DOMAIN"
set_line backend.env DEFAULT_FROM_EMAIL "VRC Rides QA <no-reply@vrcrides.com>"
# Real email through Amazon SES (the VM's role), ONLY to the QA allow list (SSM qa-email-allow); every other
# address stays in the test mailbox (Mailpit). Replies go to vrcrides@gmail.com.
set_line backend.env EMAIL_DELIVERY ses
set_line backend.env SES_REGION us-west-2
set_line backend.env SES_CONFIGURATION_SET vrcrides-staging
set_line backend.env EMAIL_REPLY_TO vrcrides@gmail.com
set_line backend.env QA_EMAIL_ALLOW "$(param qa-email-allow | tr ' ' ',')"
set_line backend.env SES_EVENTS_TOPIC_ARN \
  "arn:aws:sns:us-west-2:$(aws sts get-caller-identity --query Account --output text):vrcrides-staging-ses-events"
# Open QA site: no access key (an empty key turns the API gate off and the web sends no header).
set_line .env STAGING_ACCESS_KEY ""
set_line backend.env STAGING_ACCESS_KEY ""
# Most addresses get no real email on QA (they stay in the test mailbox), so new QA accounts are confirmed at sign-up.
set_line backend.env QA_AUTO_VERIFY_EMAIL True
# QA helpers: "Use sample documents" (approved automatically), the "Test payment, no real money" step while
# there are no Stripe test keys, and the guest's trip link on screen. Refused by the API on the live site.
set_line backend.env QA_TOOLS True
# QA testers share a few addresses: allow more guest bookings per address per hour than live (6); the
# per-email limit (3 an hour) and the short card-step hold stay as on the live site.
set_line backend.env THROTTLE_GUEST_BOOKING 30/hour
# VRC Rides' own address for the contact form and admin notices.
set_line backend.env SUPPORT_EMAIL vrcrides@gmail.com
set_line backend.env ADMIN_ALERT_EMAILS vrcrides@gmail.com

# The demo accounts' password on this internet-facing site (the public demo password is not used here).
if [ -z "$(param demo-password)" ]; then put_secret demo-password "Vrc-$(rand 12)"; fi

# Every run: test keys from SSM (empty when not set yet). Changed keys make compose rebuild the web
# app (they are build arguments) and recreate the API containers.
set_line .env STRIPE_PUBLISHABLE_KEY_TEST "$(param stripe-publishable-key)"
set_line .env MAPBOX_PUBLIC_TOKEN "$(param mapbox-token)"
set_line backend.env STRIPE_SECRET_KEY "$(param stripe-secret-key)"
set_line backend.env STRIPE_PUBLISHABLE_KEY "$(param stripe-publishable-key)"
set_line backend.env STRIPE_WEBHOOK_SECRET "$(param stripe-webhook-secret)"
set_line backend.env STRIPE_CONNECT_WEBHOOK_SECRET "$(param stripe-connect-webhook-secret)"
set_line backend.env STRIPE_ACCOUNTS_WEBHOOK_SECRET "$(param stripe-accounts-webhook-secret)"

C="docker compose -f docker-compose.staging.yml -f ../aws/compose.aws.yml"
$C up -d --build
# Upload volumes made before the image owned /data were root-owned; the app could not save photos.
$C run --rm -T --no-deps --user root --entrypoint sh api -c "chown -R app:app /data/media /data/private"
$C exec -T api python manage.py make_photo_versions >/dev/null || true
$C ps
echo "INSTALL DONE"
