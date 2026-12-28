#!/bin/bash
# Encrypts the QA test site's logins for one person: the website password, the access key the app build
# needs and the demo accounts' password, to the certificate in SEAL_CERT (PEM; its private key never
# leaves that person's computer). Writes sealed.pem; nothing is printed.
#   Open it:  openssl cms -decrypt -inform PEM -in sealed.pem -inkey seal-key.pem
set -euo pipefail
export MSYS_NO_PATHCONV=1
REGION="${REGION:-us-west-2}"
: "${SEAL_CERT:?set SEAL_CERT}"
get() { aws ssm get-parameter --region "$REGION" --with-decryption --name "/vrcrides/staging/$1" --query Parameter.Value --output text; }
cert="$(mktemp)"; printf '%s\n' "$SEAL_CERT" > "$cert"
{
  echo "# VRC Rides QA test site"
  echo "website=https://qa.vrcrides.com"
  echo "test_mailbox=https://qa.vrcrides.com/mail/  (same user and password)"
  echo "website_user=vrc"
  echo "website_password=$(get web-password)"
  echo "staging_access_key=$(get staging-access-key)"
  echo "demo_password=$(get demo-password)"
} | openssl cms -encrypt -aes256 -outform PEM -out sealed.pem "$cert"
rm -f "$cert"
echo "sealed.pem written"
