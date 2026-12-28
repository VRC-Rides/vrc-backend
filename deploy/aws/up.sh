#!/bin/bash
# Creates the VRC Rides QA test site (qa.vrcrides.com) in the VRC Rides AWS member account. Run it from
# vrc-backend/deploy/aws on your computer, after the steps in README.md. Safe to run again.
#
#   VRC_ACCOUNT_ID=<12 digits> ALERT_EMAIL=<you> ./up.sh
#
# Usually run by GitHub Actions (.github/workflows/staging.yml, task "up"), signed in through the
# vrcrides-github-infra role, with NO_PROMPT=1. By hand it needs the aws CLI signed in to the VRC
# Rides account; the optional test keys are then asked for.
set -euo pipefail
# Git Bash on Windows would turn "/vrcrides/..." into a Windows path before aws sees it.
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")"
REGION="${REGION:-us-west-2}"
STACK=vrcrides-staging
# Test sites are always qa.<domain> and api.qa.<domain>. Internal AWS names (stack, SSM path,
# roles) keep "staging": the CloudShell bootstrap depends on them.
WEB_DOMAIN="${WEB_DOMAIN:-qa.vrcrides.com}"
API_DOMAIN="${API_DOMAIN:-api.qa.vrcrides.com}"
: "${VRC_ACCOUNT_ID:?set VRC_ACCOUNT_ID to the VRC Rides member account id}"
: "${ALERT_EMAIL:?set ALERT_EMAIL for budget and outage alerts}"
P=/vrcrides/staging

# 1. Refuse to run anywhere but the VRC Rides account.
account="$(aws sts get-caller-identity --query Account --output text)"
if [ "$account" != "$VRC_ACCOUNT_ID" ]; then
  echo "Signed in to account $account, not $VRC_ACCOUNT_ID. Stopping." >&2; exit 1
fi

# 2. Optional test-mode keys, read without echo and stored encrypted in SSM (never in git).
#    Asked when missing; CHANGE_KEYS=1 asks again for all of them (Enter keeps the stored one).
#    The VM copies them on every run, so keys added or changed later are applied.
put_secret() { aws ssm put-parameter --region "$REGION" --type SecureString --overwrite --name "$P/$1" --value "$2" >/dev/null; }
has_param() { aws ssm get-parameter --region "$REGION" --name "$P/$1" >/dev/null 2>&1; }
get_secret() { aws ssm get-parameter --region "$REGION" --with-decryption --name "$P/$1" --query Parameter.Value --output text 2>/dev/null || true; }
new_stripe_key=no
# 2a. From GitHub (CI): environment secrets STRIPE_TEST_SECRET_KEY / STRIPE_TEST_PUBLISHABLE_KEY, test keys only.
#     Stored when new or changed; an unset secret keeps what SSM has.
for pair in "stripe-secret-key:${STRIPE_TEST_SECRET_KEY:-}" "stripe-publishable-key:${STRIPE_TEST_PUBLISHABLE_KEY:-}"; do
  name="${pair%%:*}"; value="${pair#*:}"
  [ -n "$value" ] || continue
  case "$name:$value" in
    *:sk_live*|*:rk_live*|*:pk_live*) echo "Live key refused. Test keys only." >&2; exit 1;;
    stripe-secret-key:sk_test_*|stripe-secret-key:rk_test_*|stripe-publishable-key:pk_test_*) ;;
    *) echo "$name from GitHub is not a Stripe test key." >&2; exit 1;;
  esac
  if [ "$(get_secret "$name")" != "$value" ]; then
    put_secret "$name" "$value"
    if [ "$name" = stripe-secret-key ]; then new_stripe_key=yes; fi
    echo "$name updated from GitHub"
  fi
done
unset pair value
for name in stripe-secret-key stripe-publishable-key mapbox-token; do
  if [ "${NO_PROMPT:-0}" = 1 ]; then break; fi
  if [ "${CHANGE_KEYS:-0}" = 1 ] || ! has_param "$name"; then
    read -r -s -p "$name (Enter to skip or keep): " value; echo
    case "$name:$value" in
      *:sk_live*|*:rk_live*|*:pk_live*) echo "Live key refused. Test keys only." >&2; exit 1;;
      stripe-secret-key:?*) case "$value" in sk_test_*|rk_test_*) ;; *) echo "Not a Stripe test secret key." >&2; exit 1;; esac;;
      stripe-publishable-key:?*) case "$value" in pk_test_*) ;; *) echo "Not a Stripe test publishable key." >&2; exit 1;; esac;;
    esac
    if [ -n "$value" ]; then
      put_secret "$name" "$value"
      if [ "$name" = stripe-secret-key ]; then new_stripe_key=yes; fi
    fi
  fi
done

# 2b. The three Stripe test webhooks the site needs (platform, connected accounts, Accounts v2).
#     Made by script with the test key; a new key makes them again. Without a key: skipped.
stripe_key="$(get_secret stripe-secret-key)"
if [ -n "$stripe_key" ]; then
  want=""
  for pair in platform:stripe-webhook-secret connect:stripe-connect-webhook-secret accounts:stripe-accounts-webhook-secret; do
    if [ "$new_stripe_key" = yes ] || ! has_param "${pair#*:}"; then want="$want${want:+,}${pair%%:*}"; fi
  done
  if [ -n "$want" ]; then
    PY="$(for c in python3 python; do command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null && { echo "$c"; break; }; done)"
    [ -n "$PY" ] || { echo "Python 3 is needed to create the Stripe webhooks." >&2; exit 1; }
    made="$(STRIPE_KEY="$stripe_key" API_DOMAIN="$API_DOMAIN" WANT="$want" "$PY" stripe_webhooks.py)"
    while IFS='=' read -r name value; do
      value="${value%$'\r'}"
      if [ -n "$name" ]; then put_secret "$name" "$value"; fi
    done <<< "$made"
    echo "Stripe test webhooks made: $want"
  fi
fi
unset stripe_key made

# 2c. QA email and QA accounts (environment secrets QA_EMAIL_ALLOW and QA_ACCOUNT_EMAILS, never in git):
#     the addresses that may get real email from QA, and which address is the admin, owner and renter test
#     account. Each test account's password comes from the environment secret QA_<ROLE>_PASSWORD (made on
#     Srini's PC, which keeps the only copy outside AWS) and is kept in SSM. Without that secret a strong one is
#     made once here. Never printed, never uploaded. An unset secret keeps what SSM has.
[ -z "${QA_EMAIL_ALLOW:-}" ] || [ "$(get_secret qa-email-allow)" = "$QA_EMAIL_ALLOW" ] \
  || { put_secret qa-email-allow "$QA_EMAIL_ALLOW"; echo "QA email allow list updated from GitHub"; }
[ -z "${QA_ACCOUNT_EMAILS:-}" ] || [ "$(get_secret qa-account-emails)" = "$QA_ACCOUNT_EMAILS" ] \
  || { put_secret qa-account-emails "$QA_ACCOUNT_EMAILS"; echo "QA account emails updated from GitHub"; }
for role in admin owner renter; do
  var="QA_$(printf '%s' "$role" | tr '[:lower:]' '[:upper:]')_PASSWORD"
  given="${!var:-}"
  if [ -n "$given" ]; then
    [ "${#given}" -ge 16 ] || { echo "$var must be at least 16 characters"; exit 1; }
    [ "$(get_secret "qa-$role-password")" = "$given" ] \
      || { put_secret "qa-$role-password" "$given"; echo "QA $role password updated from GitHub (not shown)"; }
  elif [ -z "$(get_secret "qa-$role-password")" ]; then
    put_secret "qa-$role-password" "Vrc-$(openssl rand -base64 24 | tr -d '\r\n/+=' | cut -c1-20)"
    echo "Made the QA $role password (not shown)"
  fi
done
unset given

# 3. The code: the VM reads both repos as tarballs from the source bucket (bootstrap.yml), so it needs
#    no GitHub key. This repo is uploaded here; vrc-web by its own staging-source workflow, or here
#    when WEB_DIR points at a vrc-web checkout.
SRC="s3://vrcrides-source-$VRC_ACCOUNT_ID"
git -C ../.. archive --format=tar.gz HEAD | aws s3 cp - "$SRC/vrc-backend.tar.gz" --only-show-errors
if [ -n "${WEB_DIR:-}" ]; then
  git -C "$WEB_DIR" archive --format=tar.gz HEAD | aws s3 cp - "$SRC/vrc-web.tar.gz" --only-show-errors
fi
echo "Code uploaded: vrc-backend $(git -C ../.. rev-parse --short HEAD)"

# 4. The VM, address, backup bucket, snapshots, alarm and budget.
aws cloudformation deploy --region "$REGION" --stack-name "$STACK" --template-file staging-stack.yml \
  --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
  --parameter-overrides "AlertEmail=$ALERT_EMAIL" || {
  echo "Stack update failed. Why (newest first):" >&2
  aws cloudformation describe-stack-events --region "$REGION" --stack-name "$STACK" --max-items 40 \
    --query "StackEvents[?contains(ResourceStatus,'FAILED')].[Timestamp,LogicalResourceId,ResourceStatusReason]" \
    --output text | sed 's/[^ \t]*@[^ \t]*/<email>/g' >&2 || true
  exit 1
}
out() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
ip="$(out PublicIp)"; vm="$(out InstanceId)"
# The API container reaches the instance role (for SES) through IMDSv2, which needs two network hops from Docker.
aws ec2 modify-instance-metadata-options --region "$REGION" --instance-id "$vm" --http-tokens required \
  --http-put-response-hop-limit 2 --http-endpoint enabled >/dev/null

# 5. Install and start the site on the VM.
echo "Waiting for the VM to be reachable through SSM..."
until [ "$(aws ssm describe-instance-information --region "$REGION" --filters "Key=InstanceIds,Values=$vm" \
  --query 'length(InstanceInformationList)' --output text)" = "1" ]; do sleep 10; done
script="$(base64 -w0 install-on-vm.sh)"
cmd="$(aws ssm send-command --region "$REGION" --instance-ids "$vm" --document-name AWS-RunShellScript \
  --timeout-seconds 3600 --comment "install VRC staging" \
  --parameters "commands=[\"echo $script | base64 -d > /root/install-on-vm.sh\",\"REGION=$REGION WEB_DOMAIN=$WEB_DOMAIN API_DOMAIN=$API_DOMAIN SRC=$SRC bash /root/install-on-vm.sh\"]" \
  --query Command.CommandId --output text)"
# The built-in waiter gives up after 100 seconds; a first build takes 15 minutes or more.
status=Pending
for _ in $(seq 400); do
  status="$(aws ssm get-command-invocation --region "$REGION" --command-id "$cmd" --instance-id "$vm" \
    --query Status --output text 2>/dev/null || echo Pending)"
  case "$status" in Pending|InProgress|Delayed) sleep 10;; *) break;; esac
done
aws ssm get-command-invocation --region "$REGION" --command-id "$cmd" --instance-id "$vm" \
  --query '[StandardOutputContent,StandardErrorContent]' --output text | tail -25
if [ "$status" != Success ]; then echo "Install on the VM did not finish: $status" >&2; exit 1; fi

cat <<MSG

Add these two records in GoDaddy DNS for vrcrides.com (type A, TTL 600):
  qa       -> $ip
  api.qa   -> $ip
HTTPS starts by itself a few minutes after the names point at the VM.
QA website (open): https://$WEB_DOMAIN   test mailbox: https://$WEB_DOMAIN/mail/ (password below)

Test mailbox password (user "vrc"):
  aws ssm get-parameter --region $REGION --with-decryption --name $P/web-password --query Parameter.Value --output text
First admin:
  aws ssm start-session --region $REGION --target $vm   then
  cd /opt/vrcrides/vrc-backend/deploy/staging && sudo docker compose -f docker-compose.staging.yml run --rm api python manage.py createsuperuser
Shell on the VM (no SSH needed):
  aws ssm start-session --region $REGION --target $vm
MSG
