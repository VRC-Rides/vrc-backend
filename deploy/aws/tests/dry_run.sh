#!/bin/bash
# Dry run of up.sh + install-on-vm.sh with stand-ins for aws, gh, git, docker and Stripe.
# Creates nothing anywhere: everything happens in a temporary folder that is removed at the end.
#   bash deploy/aws/tests/dry_run.sh
# Checks: a first install without keys, a second run that adds Stripe and map keys (applied, the
# three test webhooks made, passwords and data kept), CHANGE_KEYS=1 swapping the Stripe key
# (webhooks remade), a live key refused, the GitHub Actions way (no questions)
# and a failed install on the VM failing the run.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; AWS_DIR="$(dirname "$HERE")"
PY="$(for c in python3 python; do command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null && { echo "$c"; break; }; done)"
FAKE="$(mktemp -d)"; export FAKE
STRIPE_PID=""
cleanup() { if [ -n "$STRIPE_PID" ]; then kill "$STRIPE_PID" 2>/dev/null || true; fi; if [ -z "${KEEP:-}" ]; then rm -rf -- "$FAKE"; else echo "kept $FAKE"; fi; }
trap cleanup EXIT
fails=0
check() { if eval "$2"; then echo "  ok   $1"; else echo "  FAIL $1"; fails=$((fails + 1)); fi; }

# Stand-in commands, first on PATH.
mkdir -p "$FAKE/bin"
cat > "$FAKE/bin/aws" <<EOF
#!/bin/bash
# up.sh turns off Git Bash path conversion, so hand Windows python Windows paths here.
w() { cygpath -w "\$1" 2>/dev/null || echo "\$1"; }
FAKE="\$(w "\$FAKE")" exec "$PY" "\$(w "$HERE/fake_aws.py")" "\$@"
EOF
cat > "$FAKE/bin/gh" <<'EOF'
#!/bin/bash
echo "gh $*" >> "$FAKE/gh.log"
EOF
cat > "$FAKE/bin/docker" <<'EOF'
#!/bin/bash
echo "docker $*" >> "$FAKE/docker.log"
case "$*" in *hash-password*) echo '$2a$14$fakehashfakehashfakehashfakehashfakehashfakehash';; esac
EOF
REPO_ROOT="$(dirname "$(dirname "$AWS_DIR")")"
cat > "$FAKE/bin/git" <<EOF
#!/bin/bash
echo "git \$*" >> "\$FAKE/git.log"
case "\$*" in
  *archive*) tar -czf - -C "$REPO_ROOT" deploy ;;
  *rev-parse*) echo abc1234 ;;
  *get-tar-commit-id*) cat > /dev/null; echo abc1234fakecommit ;;
esac
EOF
# Windows tar reads "C:/..." as a remote host; the VM's tar does not need this.
REAL_TAR="$(command -v tar)"
cat > "$FAKE/bin/tar" <<EOF
#!/bin/bash
exec "$REAL_TAR" --force-local "\$@"
EOF
chmod +x "$FAKE/bin/"*
export PATH="$FAKE/bin:$PATH"
# The bash that runs this script also runs the VM side (on Windows, not the WSL one).
FAKE_BASH="$(cygpath -w "$BASH" 2>/dev/null || echo "$BASH")"; export FAKE_BASH

"$PY" "$HERE/fake_stripe.py" & STRIPE_PID=$!
for _ in $(seq 50); do [ -s "$FAKE/stripe.port" ] && break; sleep 0.1; done
export STRIPE_API="http://127.0.0.1:$(cat "$FAKE/stripe.port")"

mkdir -p "$FAKE/s3" "$FAKE/webcode/app"; echo web > "$FAKE/webcode/app/page.txt"
tar -czf "$FAKE/s3/vrc-web.tar.gz" -C "$FAKE/webcode" app
export VRC_ACCOUNT_ID=111122223333 ALERT_EMAIL=alerts@example.com FAKE_ACCOUNT=111122223333
ssm() { cat "$FAKE/ssm/vrcrides__staging__$1" 2>/dev/null || true; }
VMDIR="$FAKE/vm/opt/vrc-backend/deploy/staging"
line() { grep "^$2=" "$VMDIR/$1" | cut -d= -f2-; }
creates() { grep -c '^POST' "$FAKE/stripe.log" 2>/dev/null || true; }

echo "Run 1: first install, every key skipped"
printf '\n\n\n' | bash "$AWS_DIR/up.sh" > "$FAKE/run1.log" 2>&1 || true
check "install finished" "grep -q 'INSTALL DONE' '$FAKE/run1.log'"
check "DNS records printed: qa and api.qa only" "grep -q '^  qa       -> 203.0.113.10' '$FAKE/run1.log' && grep -q '^  api.qa   -> 203.0.113.10' '$FAKE/run1.log' && ! grep -q 'staging *->\\|mail\\.' '$FAKE/run1.log'"
check "site addresses are qa.vrcrides.com and api.qa.vrcrides.com" "[ \"\$(line .env WEB_DOMAIN)\" = qa.vrcrides.com ] && [ \"\$(line .env API_DOMAIN)\" = api.qa.vrcrides.com ] && [ \"\$(line backend.env ALLOWED_HOSTS)\" = api.qa.vrcrides.com ]"
check "real email only through SES with replies to vrcrides@gmail.com" "[ \"\$(line backend.env EMAIL_DELIVERY)\" = ses ] && [ \"\$(line backend.env EMAIL_REPLY_TO)\" = vrcrides@gmail.com ] && [ \"\$(line backend.env SES_CONFIGURATION_SET)\" = vrcrides-staging ]"
check "QA test-account passwords made in SSM and never printed" "[ -s '$FAKE/ssm/vrcrides__staging__qa-owner-password' ] && ! grep -qF \"\$(cat '$FAKE/ssm/vrcrides__staging__qa-owner-password')\" '$FAKE/run1.log'"
check "instance metadata reachable from Docker (hop limit 2) for SES" "grep -q 'modify-instance-metadata-options.*--http-put-response-hop-limit 2' '$FAKE/aws.log'"
check "database password made" "[ -n \"\$(line .env DB_PASSWORD)\" ]"
check "website password stored in SSM" "[ -n \"\$(ssm web-password)\" ]"
check "no Stripe key on the VM" "[ -z \"\$(line backend.env STRIPE_SECRET_KEY)\" ]"
check "no webhooks made" "[ \"\$(creates)\" = 0 ] || [ ! -f '$FAKE/stripe.log' ]"
check "mail goes to Mailpit" "[ \"\$(line backend.env EMAIL_HOST)\" = mailpit ]"
check "code uploaded and unpacked on the VM" "[ -s '$FAKE/s3/vrc-backend.tar.gz' ] && grep -q 'vrc-backend at abc1234fakecommit' '$FAKE/vm/install.log' && [ -f '$FAKE/vm/opt/vrc-web/app/page.txt' ]"
check "no GitHub key made or used" "[ ! -f '$FAKE/gh.log' ] && ! grep -q deploy-key '$FAKE/aws.log'"
check "no key value in the aws log" "! grep -q 'sk_test\|whsec' '$FAKE/aws.log'"
db1="$(line .env DB_PASSWORD)"; sk1="$(line backend.env SECRET_KEY)"; web1="$(ssm web-password)"
hash1="$(line .env STAGING_BASIC_HASH)"

echo "Run 2: second run, Stripe and map keys added"
printf 'sk_test_first\npk_test_first\nmapbox_first\n' | bash "$AWS_DIR/up.sh" > "$FAKE/run2.log" 2>&1 || true
check "install finished" "grep -q 'INSTALL DONE' '$FAKE/run2.log'"
check "Stripe secret key applied" "[ \"\$(line backend.env STRIPE_SECRET_KEY)\" = sk_test_first ]"
check "publishable key applied to API and web" "[ \"\$(line backend.env STRIPE_PUBLISHABLE_KEY)\" = pk_test_first ] && [ \"\$(line .env STRIPE_PUBLISHABLE_KEY_TEST)\" = pk_test_first ]"
check "map key applied to web" "[ \"\$(line .env MAPBOX_PUBLIC_TOKEN)\" = mapbox_first ]"
check "three webhooks made" "[ \"\$(creates)\" = 3 ]"
check "platform webhook secret applied" "[ \"\$(line backend.env STRIPE_WEBHOOK_SECRET)\" = \"\$(ssm stripe-webhook-secret)\" ] && [ -n \"\$(ssm stripe-webhook-secret)\" ]"
check "connect webhook secret applied" "[ \"\$(line backend.env STRIPE_CONNECT_WEBHOOK_SECRET)\" = \"\$(ssm stripe-connect-webhook-secret)\" ] && [ -n \"\$(ssm stripe-connect-webhook-secret)\" ]"
check "accounts webhook secret applied" "[ \"\$(line backend.env STRIPE_ACCOUNTS_WEBHOOK_SECRET)\" = \"\$(ssm stripe-accounts-webhook-secret)\" ] && [ -n \"\$(ssm stripe-accounts-webhook-secret)\" ]"
check "database password kept" "[ \"\$(line .env DB_PASSWORD)\" = '$db1' ]"
check "Django secret kept" "[ \"\$(line backend.env SECRET_KEY)\" = '$sk1' ]"
check "website password and hash kept" "[ \"\$(ssm web-password)\" = '$web1' ] && [ \"\$(line .env STAGING_BASIC_HASH)\" = \"\$hash1\" ]"
check "QA site open: no access key on API or web" "[ -z \"\$(line .env STAGING_ACCESS_KEY)\" ] && [ -z \"\$(line backend.env STAGING_ACCESS_KEY)\" ]"
check "new QA accounts confirmed automatically" "[ \"\$(line backend.env QA_AUTO_VERIFY_EMAIL)\" = True ]"
check "contact form and admin notices go to vrcrides@gmail.com" "[ \"\$(line backend.env SUPPORT_EMAIL)\" = vrcrides@gmail.com ] && [ \"\$(line backend.env ADMIN_ALERT_EMAILS)\" = vrcrides@gmail.com ]"
check "no duplicate lines in env files" "[ -z \"\$(cut -d= -f1 '$VMDIR/backend.env' | grep -v '^#' | grep . | sort | uniq -d)\" ] && [ -z \"\$(cut -d= -f1 '$VMDIR/.env' | grep -v '^#' | grep . | sort | uniq -d)\" ]"
check "stack restarted with a rebuild" "[ \"\$(grep -c 'up -d --build' '$FAKE/docker.log')\" = 2 ]"
check "no key value in the aws log" "! grep -q 'sk_test\|whsec' '$FAKE/aws.log'"
check "no key value printed" "! grep -q 'sk_test\|whsec\|pk_test' '$FAKE/run2.log'"

echo "Run 3: nothing new, nothing remade"
renter1="$(ssm qa-renter-password)"
printf '' | QA_OWNER_PASSWORD=Given-Owner-Pass-1234 bash "$AWS_DIR/up.sh" > "$FAKE/run3.log" 2>&1 || true
check "install finished" "grep -q 'INSTALL DONE' '$FAKE/run3.log'"
check "no new webhooks" "[ \"\$(creates)\" = 3 ]"
check "QA password from the GitHub secret goes to SSM, unprinted; others kept" "[ \"\$(ssm qa-owner-password)\" = Given-Owner-Pass-1234 ] && [ \"\$(ssm qa-renter-password)\" = \"$renter1\" ] && ! grep -q Given-Owner '$FAKE/run3.log'"
if printf '' | QA_ADMIN_PASSWORD=short bash "$AWS_DIR/up.sh" > "$FAKE/run3b.log" 2>&1; then rc=0; else rc=$?; fi
check "a short QA password is refused" "[ $rc -ne 0 ] && grep -q 'at least 16' '$FAKE/run3b.log'"

echo "Run 4: CHANGE_KEYS=1, new Stripe secret key, others kept"
wh1="$(ssm stripe-webhook-secret)"
printf 'sk_test_second\n\n\n' | CHANGE_KEYS=1 bash "$AWS_DIR/up.sh" > "$FAKE/run4.log" 2>&1 || true
check "new key applied" "[ \"\$(line backend.env STRIPE_SECRET_KEY)\" = sk_test_second ]"
check "publishable and map keys kept" "[ \"\$(line .env STRIPE_PUBLISHABLE_KEY_TEST)\" = pk_test_first ] && [ \"\$(line .env MAPBOX_PUBLIC_TOKEN)\" = mapbox_first ]"
check "webhooks remade, old ones removed" "[ \"\$(creates)\" = 6 ] && [ \"\$(grep -c '^DELETE' '$FAKE/stripe.log')\" = 3 ]"
check "new webhook secret applied" "[ \"\$(line backend.env STRIPE_WEBHOOK_SECRET)\" != '$wh1' ]"
check "database password still kept" "[ \"\$(line .env DB_PASSWORD)\" = '$db1' ]"

echo "Run 5: a live key is refused"
before="$(cat "$VMDIR/backend.env")"
if printf 'sk_live_nope\n' | CHANGE_KEYS=1 bash "$AWS_DIR/up.sh" > "$FAKE/run5.log" 2>&1; then rc=0; else rc=$?; fi
check "stopped with an error" "[ $rc != 0 ] && grep -q 'Live key refused' '$FAKE/run5.log'"
check "live key not stored" "[ \"\$(ssm stripe-secret-key)\" = sk_test_second ]"
check "VM settings unchanged" "[ \"\$(cat '$VMDIR/backend.env')\" = \"\$before\" ]"

echo "Run 6: wrong AWS account is refused"
if printf '' | FAKE_ACCOUNT=999999999999 bash "$AWS_DIR/up.sh" > "$FAKE/run6.log" 2>&1; then rc=0; else rc=$?; fi
check "stopped before doing anything" "[ $rc != 0 ] && grep -q 'not 111122223333' '$FAKE/run6.log'"

echo "Run 7: as GitHub Actions runs it (NO_PROMPT=1)"
demo1="$(ssm demo-password)"
if NO_PROMPT=1 bash "$AWS_DIR/up.sh" < /dev/null > "$FAKE/run7.log" 2>&1; then rc=0; else rc=$?; fi
check "finished without asking" "[ $rc = 0 ] && grep -q 'INSTALL DONE' '$FAKE/run7.log' && ! grep -q 'Enter to skip' '$FAKE/run7.log'"
check "settings files kept across a code update" "[ \"\$(line .env DB_PASSWORD)\" = '$db1' ]"
check "demo password made once and kept" "[ -n '$demo1' ] && [ \"\$(ssm demo-password)\" = '$demo1' ]"
check "keys from earlier runs still applied" "[ \"\$(line backend.env STRIPE_SECRET_KEY)\" = sk_test_second ]"

check "QA helpers on" "[ \"\$(line backend.env QA_TOOLS)\" = True ]"

echo "Run 7c: Stripe test keys from GitHub secrets (as CI passes them)"
if STRIPE_TEST_SECRET_KEY=sk_test_github STRIPE_TEST_PUBLISHABLE_KEY=pk_test_github NO_PROMPT=1 bash "$AWS_DIR/up.sh" < /dev/null > "$FAKE/run7c.log" 2>&1; then rc=0; else rc=$?; fi
check "keys from GitHub applied" "[ $rc = 0 ] && [ \"\$(line backend.env STRIPE_SECRET_KEY)\" = sk_test_github ] && [ \"\$(line .env STRIPE_PUBLISHABLE_KEY_TEST)\" = pk_test_github ]"
check "key value never printed" "! grep -q sk_test_github '$FAKE/run7c.log'"
if STRIPE_TEST_SECRET_KEY=sk_live_github NO_PROMPT=1 bash "$AWS_DIR/up.sh" < /dev/null > "$FAKE/run7d.log" 2>&1; then rc=0; else rc=$?; fi
check "live key from GitHub refused" "[ $rc != 0 ] && grep -q 'Live key refused' '$FAKE/run7d.log' && [ \"\$(line backend.env STRIPE_SECRET_KEY)\" = sk_test_github ]"

echo "Run 7b: a VM installed under the old staging names is moved to the qa names"
for f in .env backend.env; do sed -i 's/qa\.vrcrides\.com/staging.vrcrides.com/g; s/VRC Rides QA/VRC Rides staging/' "$VMDIR/$f"; done
if NO_PROMPT=1 bash "$AWS_DIR/up.sh" < /dev/null > "$FAKE/run7b.log" 2>&1; then rc=0; else rc=$?; fi
check "finished" "[ $rc = 0 ] && grep -q 'INSTALL DONE' '$FAKE/run7b.log'"
check "no staging address left in the VM settings" "! grep -hv '^#' '$VMDIR/.env' '$VMDIR/backend.env' | grep -q 'staging\.vrcrides'"
check "web and API addresses moved" "[ \"\$(line .env WEB_DOMAIN)\" = qa.vrcrides.com ] && [ \"\$(line .env API_DOMAIN)\" = api.qa.vrcrides.com ]"
check "API accepts the new names" "[ \"\$(line backend.env ALLOWED_HOSTS)\" = api.qa.vrcrides.com ] && [ \"\$(line backend.env CORS_ALLOWED_ORIGINS)\" = https://qa.vrcrides.com ] && [ \"\$(line backend.env FRONTEND_BASE_URL)\" = https://qa.vrcrides.com ] && [ \"\$(line backend.env COOKIE_DOMAIN)\" = .qa.vrcrides.com ]"
check "email photos point at the API, where photos are served" "[ \"\$(line backend.env PUBLIC_API_URL)\" = https://api.qa.vrcrides.com ]"
check "emails say QA and come from the SES-verified vrcrides.com" "[ \"\$(line backend.env DEFAULT_FROM_EMAIL)\" = 'VRC Rides QA <no-reply@vrcrides.com>' ]"
check "passwords and data kept" "[ \"\$(line .env DB_PASSWORD)\" = '$db1' ] && [ \"\$(line backend.env SECRET_KEY)\" = '$sk1' ] && [ \"\$(ssm web-password)\" = '$web1' ]"
check "no duplicate lines in env files" "[ -z \"\$(cut -d= -f1 '$VMDIR/backend.env' | grep -v '^#' | grep . | sort | uniq -d)\" ] && [ -z \"\$(cut -d= -f1 '$VMDIR/.env' | grep -v '^#' | grep . | sort | uniq -d)\" ]"

echo "Run 8: a failed install on the VM fails the run"
if NO_PROMPT=1 FAKE_INSTALL_FAILS=1 bash "$AWS_DIR/up.sh" < /dev/null > "$FAKE/run8.log" 2>&1; then rc=0; else rc=$?; fi
check "stopped with an error" "[ $rc != 0 ] && grep -q 'did not finish' '$FAKE/run8.log'"

echo "Static: the VM may write every setting install-on-vm.sh makes"
for name in $(grep -o 'put_secret [a-z-]*' "$AWS_DIR/install-on-vm.sh" | awk '{print $2}' | sort -u); do
  check "VM role allows writing $name" "grep -q 'parameter/vrcrides/staging/$name\$' '$AWS_DIR/staging-stack.yml'"
done

echo "Static: uploads can be saved"
check "image makes the upload folders for the app user" "grep -q 'chown -R app:app /data' '$(dirname "$AWS_DIR")/../Dockerfile'"
check "install repairs upload folders made before that" "grep -q 'chown -R app:app /data/media /data/private' '$AWS_DIR/install-on-vm.sh'"
check "seed task stops on the first error" "grep -A4 'name: seed' '$(dirname "$AWS_DIR")/../.github/workflows/staging.yml' | grep -q 'set -e'"

check "restore test finds its bucket without listing all buckets" "! grep -q 'aws s3 ls |' '$(dirname "$AWS_DIR")/../.github/workflows/staging.yml'"

echo "Static: the test mailbox is under the website address, behind its password"
check "Mailpit served at /mail" "grep -q 'MP_WEBROOT: \"mail\"' '$AWS_DIR/compose.aws.yml'"
check "website block takes the mailbox route" "awk '/^\{\\\$WEB_DOMAIN\}/,/^\}/' '$(dirname "$AWS_DIR")/staging/Caddyfile' | grep -q 'import /etc/caddy/web-extra/\*.caddy'"
check "mailbox route goes to Mailpit" "grep -q 'handle /mail\*' '$AWS_DIR/mail.caddy' && grep -q 'reverse_proxy mailpit:8025' '$AWS_DIR/mail.caddy' && ! grep -q 'mail\.{' '$AWS_DIR/mail.caddy'"
check "mailbox file mounted into the website block" "grep -q 'mail.caddy:/etc/caddy/web-extra/mail.caddy' '$AWS_DIR/compose.aws.yml'"

echo "Static: status reports Spot stops and the real cost"
WF="$(dirname "$AWS_DIR")/../.github/workflows/staging.yml"
check "status counts Spot interruptions" "grep -A20 'name: status' '$WF' | grep -q 'BidEvictedEvent'"
check "status shows month-to-date cost" "grep -A20 'name: status' '$WF' | grep -q 'ce get-cost-and-usage'"

echo "Static: the QA website is open; the test mailbox keeps its own password"
CADDY="$(dirname "$AWS_DIR")/staging/Caddyfile"
check "no password box on the website" "! awk '/^\{\\\$WEB_DOMAIN\}/,/^\}/' '$CADDY' | grep -q basic_auth"
check "mailbox asks for its password" "awk '/handle \/mail\*/,/^\}/' '$AWS_DIR/mail.caddy' | grep -q basic_auth"
check "web build does not need an access key" "! grep -q 'STAGING_ACCESS_KEY:?' '$(dirname "$AWS_DIR")/staging/docker-compose.staging.yml'"
check "no logins artifact or seal step" "! grep -q -e upload-artifact -e seal.sh '$AWS_DIR/../../.github/workflows/staging.yml'"

check "a failed stack update prints why" "grep -q 'describe-stack-events' '$AWS_DIR/up.sh'"

if [ "$fails" = 0 ]; then echo "DRY RUN PASSED"; else echo "DRY RUN: $fails check(s) failed"; exit 1; fi
