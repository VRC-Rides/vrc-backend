#!/bin/bash
# One-time AWS bootstrap for VRC Rides, run by Srini in AWS CloudShell in the MANAGEMENT account
# (same method as BhojanGo, 18 Dec 2026). It deploys bootstrap.yml as a service-managed StackSet to the
# VRC Rides member account only (830406157030, us-west-2), and changes nothing in any other account.
# Safe to run again.
#
# Make the single upload file:  bash deploy/aws/bootstrap-cloudshell.sh --bundle > VRC-Rides-AWS-bootstrap.sh
# In CloudShell:                 bash VRC-Rides-AWS-bootstrap.sh
set -euo pipefail
ACCOUNT=830406157030
REGION=us-west-2
NAME=vrcrides-github-infra
SELF="${BASH_SOURCE[0]}"

if [ "${1:-}" = --bundle ]; then
  # One file for CloudShell: the template in a variable, then this script.
  echo '#!/bin/bash'
  echo "BUNDLED_TEMPLATE=\"\$(cat <<'END_OF_TEMPLATE'"
  cat "$(dirname "$SELF")/bootstrap.yml"
  echo 'END_OF_TEMPLATE'
  echo ')"'
  tail -n +2 "$SELF"
  exit 0
fi
tpl="$(mktemp)"
if [ -n "${BUNDLED_TEMPLATE:-}" ]; then printf '%s\n' "$BUNDLED_TEMPLATE" > "$tpl"
else cp "$(dirname "$SELF")/bootstrap.yml" "$tpl"; fi

me="$(aws sts get-caller-identity --query Account --output text)"
mgmt="$(aws organizations describe-organization --query Organization.MasterAccountId --output text)"
if [ "$me" != "$mgmt" ]; then echo "Run this in the management account ($mgmt), not $me." >&2; exit 1; fi
status="$(aws organizations describe-account --account-id "$ACCOUNT" --query Account.Status --output text)"
echo "VRC Rides account $ACCOUNT: $status"
[ "$status" = ACTIVE ] || { echo "The account is not active." >&2; exit 1; }
ou="$(aws organizations list-parents --child-id "$ACCOUNT" --query 'Parents[0].Id' --output text)"
echo "It sits in $ou"

if ! aws organizations list-aws-service-access-for-organization \
     --query 'EnabledServicePrincipals[].ServicePrincipal' --output text | grep -q member.org.stacksets.cloudformation.amazonaws.com; then
  echo "Turning on trusted access for CloudFormation StackSets"
  aws cloudformation activate-organizations-access --region "$REGION"
fi

if aws cloudformation describe-stack-set --region "$REGION" --stack-set-name "$NAME" >/dev/null 2>&1; then
  echo "StackSet $NAME exists; updating it"
  op="$(aws cloudformation update-stack-set --region "$REGION" --stack-set-name "$NAME" \
        --template-body "file://$tpl" --capabilities CAPABILITY_NAMED_IAM \
        --deployment-targets "OrganizationalUnitIds=$ou,Accounts=$ACCOUNT,AccountFilterType=INTERSECTION" \
        --regions "$REGION" --query OperationId --output text)"
else
  aws cloudformation create-stack-set --region "$REGION" --stack-set-name "$NAME" \
    --description "VRC Rides GitHub OIDC provider and infra role (account $ACCOUNT only)" \
    --template-body "file://$tpl" --capabilities CAPABILITY_NAMED_IAM \
    --permission-model SERVICE_MANAGED --auto-deployment Enabled=false >/dev/null
  op="$(aws cloudformation create-stack-instances --region "$REGION" --stack-set-name "$NAME" \
        --deployment-targets "OrganizationalUnitIds=$ou,Accounts=$ACCOUNT,AccountFilterType=INTERSECTION" \
        --regions "$REGION" --query OperationId --output text)"
fi
echo "Deploying to $ACCOUNT / $REGION ..."
while :; do
  st="$(aws cloudformation describe-stack-set-operation --region "$REGION" --stack-set-name "$NAME" \
        --operation-id "$op" --query StackSetOperation.Status --output text)"
  case "$st" in RUNNING|QUEUED) sleep 10;; *) break;; esac
done
aws cloudformation list-stack-instances --region "$REGION" --stack-set-name "$NAME" \
  --query 'Summaries[].[Account,Region,Status,StatusReason]' --output text
rm -f "$tpl"
if [ "$st" = SUCCEEDED ]; then echo "DONE: tell Claude the VRC Rides bootstrap is done."
else echo "Not finished ($st). Send Claude the lines above."; exit 1; fi
