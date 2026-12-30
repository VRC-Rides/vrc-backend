#!/bin/bash
# The public page at www.vrcrides.com (deploy/site/public), in the VRC Rides account, apart from the QA site.
# Run by .github/workflows/staging.yml, task "site" (and every hour until the certificate is attached).
#   1. Asks ACM (us-east-1) for a certificate for www.vrcrides.com and prints the one DNS record it needs.
#   2. Deploys site-stack.yml: a private bucket and a CloudFront distribution. While the certificate is still
#      waiting for that record, the page is served only at the cloudfront.net address (to check it); once ACM has
#      issued it, www.vrcrides.com is attached.
#   3. Uploads the files and clears CloudFront's copy.
# GoDaddy holds the DNS: this never changes DNS. It prints the records to add and whether each is in place.
set -euo pipefail
export MSYS_NO_PATHCONV=1
SITE_REGION=us-east-1
STACK=vrcrides-site
DOMAIN=www.vrcrides.com
ONLY_IF_WAITING="${ONLY_IF_WAITING:-}"
: "${VRC_ACCOUNT_ID:?set VRC_ACCOUNT_ID}"
here="$(cd "$(dirname "$0")" && pwd)"
files="$here/../site/public"

account="$(aws sts get-caller-identity --query Account --output text)"
[ "$account" = "$VRC_ACCOUNT_ID" ] || { echo "Signed in to $account, not $VRC_ACCOUNT_ID. Stopping." >&2; exit 1; }
acm() { aws acm --region "$SITE_REGION" "$@"; }
out() { aws cloudformation describe-stacks --region "$SITE_REGION" --stack-name "$STACK" \
          --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text 2>/dev/null || true; }

# The hourly run stops here once the address is attached: nothing left to wait for.
if [ -n "$ONLY_IF_WAITING" ] && [ "$(out HasCertificate)" = yes ]; then
  echo "www.vrcrides.com is attached; nothing to do."
  exit 0
fi

# 1. Certificate (one per account; asked for once, reused after).
cert="$(acm list-certificates --certificate-statuses PENDING_VALIDATION ISSUED \
          --query "CertificateSummaryList[?DomainName=='$DOMAIN'].CertificateArn | [0]" --output text)"
if [ -z "$cert" ] || [ "$cert" = None ]; then
  cert="$(acm request-certificate --domain-name "$DOMAIN" --validation-method DNS \
            --idempotency-token vrcridessite --query CertificateArn --output text)"
  echo "Asked ACM for a certificate for $DOMAIN"
  sleep 15
fi
status="$(acm describe-certificate --certificate-arn "$cert" --query Certificate.Status --output text)"
read -r vname vvalue < <(acm describe-certificate --certificate-arn "$cert" \
  --query 'Certificate.DomainValidationOptions[0].ResourceRecord.[Name,Value]' --output text)
echo "Certificate: $status"

# 2. Stack: the address is attached only once the certificate is issued.
param=""
[ "$status" = ISSUED ] && param="$cert"
if [ -n "$ONLY_IF_WAITING" ] && [ -z "$param" ] && [ -n "$(out DistributionId)" ]; then
  echo "Still waiting for the certificate record at GoDaddy; nothing to do."
  exit 0
fi
aws cloudformation deploy --region "$SITE_REGION" --stack-name "$STACK" --template-file "$here/site-stack.yml" \
  --parameter-overrides "CertificateArn=$param" --no-fail-on-empty-changeset

# 3. Files: pages are checked again within 5 minutes, fonts and pictures kept for a day.
bucket="$(out BucketName)"; dist="$(out DistributionId)"; cfdomain="$(out DistributionDomain)"
aws s3 sync "$files" "s3://$bucket" --delete --exclude "*" --include "*.html" --include "*.txt" --include "*.xml" \
  --cache-control "public, max-age=300" --only-show-errors
aws s3 sync "$files" "s3://$bucket" --delete --exclude "*.html" --exclude "*.txt" --exclude "*.xml" \
  --cache-control "public, max-age=86400" --only-show-errors
aws cloudfront create-invalidation --distribution-id "$dist" --paths "/*" --query Invalidation.Status --output text

echo
echo "== Public page"
echo "Check it now at: https://$cfdomain"
echo "www.vrcrides.com attached: $(out HasCertificate)"
if [ "$(out HasCertificate)" = yes ]; then
  # Before GoDaddy points www here: ask CloudFront for www.vrcrides.com directly and let curl check the certificate.
  ip="$(getent hosts "$cfdomain" | awk 'NR==1 {print $1}')"
  code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 --resolve "$DOMAIN:443:$ip" "https://$DOMAIN/" || true)"
  if [ "$code" = 200 ]; then echo "https://$DOMAIN answers with a valid certificate: yes"
  else echo "https://$DOMAIN answers with a valid certificate: not yet ($code)"; fi
fi
echo
echo "== GoDaddy (vrcrides.com > DNS). Names are as GoDaddy's form wants them."
short="${vname%.vrcrides.com.}"
if nslookup -type=CNAME "${vname%.}" 8.8.8.8 2>/dev/null | grep -qi "${vvalue%.}"; then state="in place"; else state="ADD NOW"; fi
echo "1. ADD    CNAME  $short  ->  ${vvalue%.}   ($state; lets Amazon issue the https certificate)"
if nslookup -type=CNAME www.vrcrides.com 8.8.8.8 2>/dev/null | grep -qi "$cfdomain"; then state="in place"; else state="after row 1 shows 'in place' and attached is yes"; fi
echo "2. EDIT   CNAME  www  ->  $cfdomain   ($state)"
echo "3. FORWARD  vrcrides.com  ->  https://www.vrcrides.com  (permanent 301, forward only; replaces the @ A records)"
