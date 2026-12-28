#!/bin/bash
# Runs shell commands on the test VM through SSM and prints their output; exits non-zero if they fail.
#   ./vm.sh 'cd /opt/vrcrides/vrc-backend/deploy/staging && docker compose ps'
# Inside the commands, $S is the staging folder and $C the docker compose command used there.
set -euo pipefail
export MSYS_NO_PATHCONV=1
REGION="${REGION:-us-west-2}"
vm="$(aws cloudformation describe-stacks --region "$REGION" --stack-name vrcrides-staging \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)"
prelude='S=/opt/vrcrides/vrc-backend/deploy/staging; C="docker compose -f $S/docker-compose.staging.yml -f $S/../aws/compose.aws.yml"; P=/vrcrides/staging; param() { aws ssm get-parameter --region '"$REGION"' --with-decryption --name "$P/$1" --query Parameter.Value --output text; }; cd $S'
body="$(printf '%s\n%s\n' "$prelude" "$1" | base64 -w0)"
cmd="$(aws ssm send-command --region "$REGION" --instance-ids "$vm" --document-name AWS-RunShellScript \
  --timeout-seconds "${TIMEOUT:-3600}" --comment "${COMMENT:-vm.sh}" \
  --parameters "commands=[\"echo $body | base64 -d > /root/vm-task.sh\",\"bash /root/vm-task.sh\"]" \
  --query Command.CommandId --output text)"
status=Pending
for _ in $(seq 400); do
  status="$(aws ssm get-command-invocation --region "$REGION" --command-id "$cmd" --instance-id "$vm" \
    --query Status --output text 2>/dev/null || echo Pending)"
  case "$status" in Pending|InProgress|Delayed) sleep 5;; *) break;; esac
done
aws ssm get-command-invocation --region "$REGION" --command-id "$cmd" --instance-id "$vm" \
  --query '[StandardOutputContent,StandardErrorContent]' --output text
[ "$status" = Success ] || { echo "VM command: $status" >&2; exit 1; }
