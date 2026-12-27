#!/bin/bash
# Runs ON the test VM (sent by up.sh through SSM). Safe to run again: existing settings are kept.
set -euo pipefail
REGION="${REGION:?}"; WEB_DOMAIN="${WEB_DOMAIN:?}"; API_DOMAIN="${API_DOMAIN:?}"; BRANCH="${BRANCH:-main}"
P=/vrcrides/staging
param() { aws ssm get-parameter --region "$REGION" --with-decryption --name "$P/$1" --query Parameter.Value --output text 2>/dev/null || true; }
put_secret() { aws ssm put-parameter --region "$REGION" --type SecureString --overwrite --name "$P/$1" --value "$2" >/dev/null; }
rand() { openssl rand -base64 "$1" | tr -d '\n/+=' ; }

until [ -f /var/lib/vrcrides-bootstrap-done ]; do sleep 5; done
mkdir -p /opt/vrcrides && cd /opt/vrcrides

for repo in vrc-backend vrc-web; do
  key=/root/.ssh/$repo; mkdir -p /root/.ssh; chmod 700 /root/.ssh
  param "deploy-key-$repo" > "$key"; chmod 600 "$key"
  export GIT_SSH_COMMAND="ssh -i $key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
  if [ ! -d "$repo" ]; then git clone --branch "$BRANCH" "git@github.com:VRC-Rides/$repo.git" "$repo"
  else git -C "$repo" fetch origin "$BRANCH" && git -C "$repo" checkout "$BRANCH" && git -C "$repo" pull --ff-only; fi
  git -C "$repo" config core.sshCommand "ssh -i $key -o IdentitiesOnly=yes"
done

cd /opt/vrcrides/vrc-backend/deploy/staging
if [ ! -f .env ]; then
  web_password="$(param web-password)"; [ -n "$web_password" ] || { web_password="$(rand 18)"; put_secret web-password "$web_password"; }
  hash="$(docker run --rm caddy:2-alpine caddy hash-password --plaintext "$web_password")"
  access_key="$(rand 32)"
  sed -e "s|^WEB_DOMAIN=.*|WEB_DOMAIN=$WEB_DOMAIN|" -e "s|^API_DOMAIN=.*|API_DOMAIN=$API_DOMAIN|" \
      -e "s|^DB_PASSWORD=.*|DB_PASSWORD=$(rand 32)|" -e "s|^STAGING_ACCESS_KEY=.*|STAGING_ACCESS_KEY=$access_key|" \
      -e "s|^VISITOR_FORWARD_SECRET=.*|VISITOR_FORWARD_SECRET=$(rand 48)|" \
      -e "s|^STAGING_BASIC_HASH=.*|STAGING_BASIC_HASH='$hash'|" \
      -e "s|^STRIPE_PUBLISHABLE_KEY_TEST=.*|STRIPE_PUBLISHABLE_KEY_TEST=$(param stripe-publishable-key)|" \
      -e "s|^MAPBOX_PUBLIC_TOKEN=.*|MAPBOX_PUBLIC_TOKEN=$(param mapbox-token)|" \
      -e "s|^WEB_DIR=.*|WEB_DIR=/opt/vrcrides/vrc-web|" stack.env.example > .env
  put_secret staging-access-key "$access_key"
  sed -e "s|^SECRET_KEY=.*|SECRET_KEY=$(rand 48)|" -e "s|^STAGING_ACCESS_KEY=.*|STAGING_ACCESS_KEY=$access_key|" \
      -e "s|^STRIPE_SECRET_KEY=.*|STRIPE_SECRET_KEY=$(param stripe-secret-key)|" \
      -e "s|^STRIPE_PUBLISHABLE_KEY=.*|STRIPE_PUBLISHABLE_KEY=$(param stripe-publishable-key)|" \
      -e "s|^STRIPE_WEBHOOK_SECRET=.*|STRIPE_WEBHOOK_SECRET=$(param stripe-webhook-secret)|" \
      -e "s|^EMAIL_HOST=.*|EMAIL_HOST=mailpit|" -e "s|^EMAIL_PORT=.*|EMAIL_PORT=1025|" \
      -e "s|staging\.example\.com|${WEB_DOMAIN}|g" -e "s|api\.${WEB_DOMAIN}|${API_DOMAIN}|g" \
      backend.env.example > backend.env
  printf 'EMAIL_USE_TLS=False\nEMAIL_USE_SSL=False\n' >> backend.env
  chmod 600 .env backend.env
fi

C="docker compose -f docker-compose.staging.yml -f ../aws/compose.aws.yml"
$C up -d --build
$C exec -T api python manage.py make_photo_versions >/dev/null || true
$C ps
echo "INSTALL DONE"
