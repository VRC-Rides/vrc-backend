#!/bin/bash
# Removes the test site. The backup bucket and the VM disk are kept (delete them by hand if wanted).
set -euo pipefail
# Git Bash on Windows would turn "/vrcrides/..." into a Windows path before aws sees it.
export MSYS_NO_PATHCONV=1
REGION="${REGION:-us-west-2}"
: "${VRC_ACCOUNT_ID:?}"
[ "$(aws sts get-caller-identity --query Account --output text)" = "$VRC_ACCOUNT_ID" ] || { echo "Wrong account" >&2; exit 1; }
aws cloudformation delete-stack --region "$REGION" --stack-name vrcrides-staging
aws cloudformation wait stack-delete-complete --region "$REGION" --stack-name vrcrides-staging
echo "Stack removed. Kept: S3 bucket vrcrides-staging-backups-$VRC_ACCOUNT_ID and the VM's disk volume."
