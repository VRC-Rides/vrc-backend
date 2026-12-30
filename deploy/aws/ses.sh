#!/bin/bash
# Amazon SES for vrcrides.com in the VRC Rides account (us-west-2), the same way BhojanGo does it
# (infra/modules/server/email.tf): a domain identity with Easy DKIM (RSA 2048), MAIL FROM mail.vrcrides.com,
# a configuration set that suppresses bounced and complaining addresses, and an SNS topic for bounce and
# complaint events. GoDaddy holds the DNS, so this prints the records to add by hand; it never changes DNS.
# Safe to run again: it creates what is missing and prints the current status.
#
# Run by .github/workflows/staging.yml, task "ses" (role vrcrides-github-infra). The VM sends through its own
# instance role (staging-stack.yml); no AWS user or access key is created.
set -euo pipefail
export MSYS_NO_PATHCONV=1
REGION="${REGION:-us-west-2}"
DOMAIN="${SES_DOMAIN:-vrcrides.com}"
SET=vrcrides-staging
TOPIC=vrcrides-staging-ses-events
# Addresses SES may send to while the account is in the SES sandbox (QA allow list, settings.QA_EMAIL_ALLOW).
VERIFY_ADDRESSES="${SES_VERIFY_ADDRESSES:-}"
: "${VRC_ACCOUNT_ID:?set VRC_ACCOUNT_ID}"

account="$(aws sts get-caller-identity --query Account --output text)"
[ "$account" = "$VRC_ACCOUNT_ID" ] || { echo "Signed in to $account, not $VRC_ACCOUNT_ID. Stopping." >&2; exit 1; }
ses() { aws sesv2 --region "$REGION" "$@"; }

# 1. Configuration set: bounced and complaining addresses are suppressed; reputation metrics on.
if ! ses get-configuration-set --configuration-set-name "$SET" >/dev/null 2>&1; then
  ses create-configuration-set --configuration-set-name "$SET" \
    --reputation-options ReputationMetricsEnabled=true \
    --suppression-options SuppressedReasons=BOUNCE,COMPLAINT \
    --sending-options SendingEnabled=true
  echo "Created configuration set $SET"
fi
ses put-account-suppression-attributes --suppressed-reasons BOUNCE COMPLAINT

# 2. Bounce and complaint events to SNS (the API subscribes to it when SES_EVENTS_URL is set).
topic_arn="$(aws sns create-topic --region "$REGION" --name "$TOPIC" --query TopicArn --output text)"
aws sns set-topic-attributes --region "$REGION" --topic-arn "$topic_arn" --attribute-name Policy --attribute-value "{
  \"Version\": \"2012-10-17\",
  \"Statement\": [{\"Effect\": \"Allow\", \"Principal\": {\"Service\": \"ses.amazonaws.com\"}, \"Action\": \"sns:Publish\",
    \"Resource\": \"$topic_arn\", \"Condition\": {\"StringEquals\": {\"AWS:SourceAccount\": \"$account\"}}}]}"
# Delivery and delay too: the API records what happened to each real email (notifications.EmailDelivery).
dest='{"Enabled": true, "MatchingEventTypes": ["BOUNCE", "COMPLAINT", "REJECT", "DELIVERY", "DELIVERY_DELAY", "RENDERING_FAILURE"], "SnsDestination": {"TopicArn": "'"$topic_arn"'"}}'
# Create it; when it already exists, update it.
ses create-configuration-set-event-destination --configuration-set-name "$SET" \
    --event-destination-name bounces --event-destination "$dest" 2>/dev/null \
  || ses update-configuration-set-event-destination --configuration-set-name "$SET" \
    --event-destination-name bounces --event-destination "$dest"
if [ -n "${SES_EVENTS_URL:-}" ]; then
  if ! aws sns list-subscriptions-by-topic --region "$REGION" --topic-arn "$topic_arn" \
       --query 'Subscriptions[].Endpoint' --output text | tr '\t' '\n' | grep -qx "$SES_EVENTS_URL"; then
    aws sns subscribe --region "$REGION" --topic-arn "$topic_arn" --protocol https \
      --notification-endpoint "$SES_EVENTS_URL" >/dev/null
    echo "Subscribed the API to bounce and complaint events"
  fi
fi

# 3. Domain identity with Easy DKIM (RSA 2048) and MAIL FROM mail.<domain>.
if ! ses get-email-identity --email-identity "$DOMAIN" >/dev/null 2>&1; then
  ses create-email-identity --email-identity "$DOMAIN" \
    --dkim-signing-attributes NextSigningKeyLength=RSA_2048_BIT \
    --configuration-set-name "$SET" >/dev/null
  echo "Created SES identity $DOMAIN"
fi
ses put-email-identity-configuration-set-attributes --email-identity "$DOMAIN" --configuration-set-name "$SET"
ses put-email-identity-mail-from-attributes --email-identity "$DOMAIN" \
  --mail-from-domain "mail.$DOMAIN" --behavior-on-mx-failure USE_DEFAULT_VALUE

# 4. Single addresses (needed only while in the sandbox): SES mails each a link to confirm.
# The addresses come from a GitHub environment secret and are never printed.
n=0
for a in $VERIFY_ADDRESSES; do
  n=$((n + 1))
  if ! ses get-email-identity --email-identity "$a" >/dev/null 2>&1; then
    ses create-email-identity --email-identity "$a" --configuration-set-name "$SET" >/dev/null
    echo "AWS sent a confirmation link to address #$n"
    continue
  fi
  # A link lasts 24 hours. SES marks an unclicked one "Failed": send a new one. SES_RESEND="3" (address
  # numbers, as printed below) also sends a new link to an address still waiting, on request.
  state="$(aws ses get-identity-verification-attributes --region "$REGION" --identities "$a" \
             --query "VerificationAttributes.*.VerificationStatus | [0]" --output text 2>/dev/null || echo unknown)"
  if [ "$state" = Failed ] || { [ "$state" != Success ] && [[ " ${SES_RESEND:-} " == *" $n "* ]]; }; then
    aws ses verify-email-identity --region "$REGION" --email-address "$a" >/dev/null
    echo "AWS sent a new confirmation link to address #$n (was $state)"
  fi
done

# 5. Status and the records for GoDaddy (names are relative to vrcrides.com, as GoDaddy's form wants them).
echo
echo "== SES status ($REGION)"
ses get-email-identity --email-identity "$DOMAIN" \
  --query '{verified:VerifiedForSendingStatus,dkim:DkimAttributes.Status,mail_from:MailFromAttributes.MailFromDomainStatus}' --output text
ses get-account --query '{production_access:ProductionAccessEnabled,sending:SendingEnabled,max_24h:SendQuota.Max24HourSend,sent_24h:SendQuota.SentLast24Hours}' --output text
# Counts only (never addresses): what SES did with the mail of the last two weeks, per 15 minutes, for rows
# with any bounce, complaint or reject; and whether an allowed address is on the account suppression list.
echo "== SES sending, last 14 days (15-minute rows with problems; time UTC: attempts bounces complaints rejects)"
aws ses get-send-statistics --region "$REGION" \
  --query 'sort_by(SendDataPoints,&Timestamp)[?Bounces>`0`||Complaints>`0`||Rejects>`0`].[Timestamp,DeliveryAttempts,Bounces,Complaints,Rejects]' \
  --output text || true
aws ses get-send-statistics --region "$REGION" \
  --query 'sum(SendDataPoints[].DeliveryAttempts)' --output text | sed 's/^/total delivery attempts: /' || true
i=0
for a in $VERIFY_ADDRESSES; do
  i=$((i + 1))
  if ses get-suppressed-destination --email-address "$a" >/dev/null 2>&1; then
    echo "address #$i is on the SES suppression list: $(ses get-suppressed-destination --email-address "$a" \
           --query 'SuppressedDestination.Reason' --output text)"
  fi
done
i=0
for a in $VERIFY_ADDRESSES; do
  i=$((i + 1))
  echo "address #$i: $(aws ses get-identity-verification-attributes --region "$REGION" --identities "$a" \
             --query "VerificationAttributes.*.VerificationStatus | [0]" --output text 2>/dev/null || echo missing)"
done
echo
echo "== GoDaddy records for $DOMAIN (add these; change nothing that exists)"
for t in $(ses get-email-identity --email-identity "$DOMAIN" --query 'DkimAttributes.Tokens' --output text); do
  echo "CNAME  ${t}._domainkey  ->  ${t}.dkim.amazonses.com"
done
echo "MX     mail  ->  feedback-smtp.$REGION.amazonses.com  (priority 10)"
echo "TXT    mail  ->  v=spf1 include:amazonses.com ~all"
echo "(keep the existing _dmarc record as it is)"

# 6. Production access request (task "ses-request", only when Srini has said yes). Sent once: when a request is
# already pending or granted, it only prints the review status. The text is deploy/aws/ses-use-case.txt.
if [ "${SES_REQUEST:-}" = 1 ]; then
  echo
  echo "== Production access request"
  echo "Review now: $(ses get-account --query '[ProductionAccessEnabled,Details.ReviewDetails.Status,Details.ReviewDetails.CaseId]' --output text 2>&1 | tr '\t' ' ')"
  status="$(ses get-account --query 'Details.ReviewDetails.Status' --output text 2>/dev/null || echo None)"
  granted="$(ses get-account --query 'ProductionAccessEnabled' --output text)"
  if [ "$granted" = True ] || [ "$status" = PENDING ] || [ "$status" = GRANTED ]; then
    echo "Already requested: production access $granted, review $status"
  else
    ses put-account-details --production-access-enabled --mail-type TRANSACTIONAL \
      --website-url "https://$DOMAIN" --contact-language EN \
      --additional-contact-email-addresses vrcrides@gmail.com \
      --use-case-description "$(cat "$(dirname "$0")/ses-use-case.txt")" \
      && echo "Request sent." || echo "Amazon already holds a request for this account; not sent again."
  fi
  ses get-account --query '{production_access:ProductionAccessEnabled,review:Details.ReviewDetails.Status,case:Details.ReviewDetails.CaseId,mail_type:Details.MailType}' --output text
fi
