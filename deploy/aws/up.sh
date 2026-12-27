#!/bin/bash
# Creates the VRC Rides private test site in the VRC Rides AWS member account. Run it from
# vrc-backend/deploy/aws on your computer, after the steps in README.md. Safe to run again.
#
#   VRC_ACCOUNT_ID=<12 digits> ALERT_EMAIL=<you> ./up.sh
#
# Needs: aws CLI signed in to the VRC Rides account (e.g. AWS_PROFILE=vrcrides), gh signed in
# with admin on the VRC-Rides repos, ssh-keygen.
set -euo pipefail
cd "$(dirname "$0")"
REGION="${REGION:-us-west-2}"
STACK=vrcrides-staging
WEB_DOMAIN="${WEB_DOMAIN:-staging.vrcrides.com}"
API_DOMAIN="${API_DOMAIN:-api.staging.vrcrides.com}"
BRANCH="${BRANCH:-main}"
: "${VRC_ACCOUNT_ID:?set VRC_ACCOUNT_ID to the VRC Rides member account id}"
: "${ALERT_EMAIL:?set ALERT_EMAIL for budget and outage alerts}"
P=/vrcrides/staging

# 1. Refuse to run anywhere but the VRC Rides account.
account="$(aws sts get-caller-identity --query Account --output text)"
if [ "$account" != "$VRC_ACCOUNT_ID" ]; then
  echo "Signed in to account $account, not $VRC_ACCOUNT_ID. Stopping." >&2; exit 1
fi

# 2. Optional test-mode keys, read without echo and stored encrypted in SSM (never in git).
put_secret() { aws ssm put-parameter --region "$REGION" --type SecureString --overwrite --name "$P/$1" --value "$2" >/dev/null; }
has_param() { aws ssm get-parameter --region "$REGION" --name "$P/$1" >/dev/null 2>&1; }
for name in stripe-secret-key stripe-publishable-key stripe-webhook-secret mapbox-token; do
  if ! has_param "$name"; then
    read -r -s -p "$name (Enter to skip): " value; echo
    case "$name:$value" in
      stripe-secret-key:sk_live*|stripe-publishable-key:pk_live*) echo "Live key refused. Test keys only." >&2; exit 1;;
    esac
    [ -n "$value" ] && put_secret "$name" "$value"
  fi
done

# 3. Read-only deploy keys so the VM can pull the two private repos.
for repo in vrc-backend vrc-web; do
  if ! has_param "deploy-key-$repo"; then
    tmp="$(mktemp -d)"
    ssh-keygen -q -t ed25519 -N "" -C "vrcrides-staging-$repo" -f "$tmp/key"
    gh repo deploy-key add "$tmp/key.pub" --repo "VRC-Rides/$repo" --title "vrcrides-staging (read-only)"
    put_secret "deploy-key-$repo" "$(cat "$tmp/key")"
    rm -f "$tmp/key" "$tmp/key.pub"; rmdir "$tmp"
  fi
done

# 4. The VM, address, backup bucket, snapshots, alarm and budget.
aws cloudformation deploy --region "$REGION" --stack-name "$STACK" --template-file staging-stack.yml \
  --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
  --parameter-overrides "AlertEmail=$ALERT_EMAIL"
out() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
ip="$(out PublicIp)"; vm="$(out InstanceId)"

# 5. Install and start the site on the VM.
echo "Waiting for the VM to be reachable through SSM..."
until [ "$(aws ssm describe-instance-information --region "$REGION" --filters "Key=InstanceIds,Values=$vm" \
  --query 'length(InstanceInformationList)' --output text)" = "1" ]; do sleep 10; done
script="$(base64 -w0 install-on-vm.sh)"
cmd="$(aws ssm send-command --region "$REGION" --instance-ids "$vm" --document-name AWS-RunShellScript \
  --timeout-seconds 3600 --comment "install VRC staging" \
  --parameters "commands=[\"echo $script | base64 -d > /root/install-on-vm.sh\",\"REGION=$REGION WEB_DOMAIN=$WEB_DOMAIN API_DOMAIN=$API_DOMAIN BRANCH=$BRANCH bash /root/install-on-vm.sh\"]" \
  --query Command.CommandId --output text)"
aws ssm wait command-executed --region "$REGION" --command-id "$cmd" --instance-id "$vm" || true
aws ssm get-command-invocation --region "$REGION" --command-id "$cmd" --instance-id "$vm" \
  --query '[Status,StandardOutputContent]' --output text | tail -15

cat <<MSG

Add these three records in GoDaddy DNS for vrcrides.com (type A, TTL 600):
  staging        -> $ip
  api.staging    -> $ip
  mail.staging   -> $ip
HTTPS starts by itself a few minutes after the names point at the VM.

Website password (user "vrc"):
  aws ssm get-parameter --region $REGION --with-decryption --name $P/web-password --query Parameter.Value --output text
First admin:
  aws ssm start-session --region $REGION --target $vm   then
  cd /opt/vrcrides/vrc-backend/deploy/staging && sudo docker compose -f docker-compose.staging.yml run --rm api python manage.py createsuperuser
Shell on the VM (no SSH needed):
  aws ssm start-session --region $REGION --target $vm
MSG
