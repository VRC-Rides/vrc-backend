# Private test site on AWS (staging.vrcrides.com)

A password-protected copy of VRC Rides for testing with test keys only, in the VRC Rides AWS member
account **830406157030**, region us-west-2 (Oregon). It follows the DeepTrics setup: own member account,
access through a GitHub OIDC role made by a one-time StackSet from the management account (the NivasGo
and BhojanGo method), DNS by hand in GoDaddy. No AWS key exists on any PC, server or in GitHub.

## What gets created

`staging-stack.yml` (CloudFormation stack `vrcrides-staging`):

| Item | Why |
|---|---|
| 1 VM, t4g.medium Spot (2 vCPU, 4 GB, arm64), 30 GB encrypted disk | Runs the whole site: website, API, worker, database, Redis, Caddy (HTTPS) and Mailpit |
| 1 fixed public address | The three DNS names point at it |
| Firewall: ports 80 and 443 only | No SSH; commands go through Session Manager |
| Private S3 bucket, 30 days of nightly database copies | A copy of the database off the VM |
| Daily disk snapshot, 7 kept | Restores photos and documents too |
| Alarm "VM failed its system check", emails the alert address | |
| Budget `vrcrides-staging-monthly`: email at 80 % of $20 and when the forecast passes $20 | |

Two read-only deploy keys on `vrc-backend` and `vrc-web` let the VM pull the code. Test emails stay on
the VM (Mailpit at `mail.staging.vrcrides.com`, same password); none reach real people.

## Monthly cost (estimate)

| Item | About |
|---|---|
| VM t4g.medium Spot, all month | $9–10 |
| Public address | $3.65 |
| 30 GB disk | $2.40 |
| Snapshots, backup bucket, alarm, budget | $1 |
| **Total** | **about $16 a month** (limit agreed: $20) |

Stopping the VM (task `stop`) leaves about $7. Spot: AWS may stop the VM when it needs the capacity; it
starts again by itself, data kept. `UseSpot=false` in the stack makes it on-demand (about $40 in all).

## Set up once

1. **Srini, management account, CloudShell (us-west-2)**: upload `VRC-Rides-AWS-bootstrap.sh`
   (made by `bash deploy/aws/bootstrap-cloudshell.sh --bundle > VRC-Rides-AWS-bootstrap.sh`) and run
   `bash VRC-Rides-AWS-bootstrap.sh`. It deploys `bootstrap.yml` as the StackSet `vrcrides-github-infra`
   to account 830406157030 only: the GitHub OIDC provider and the role `vrcrides-github-infra`.
2. **Claude, GitHub** (done 27 Dec 2026):
   - OIDC subject with the workflow: `gh api -X PUT repos/VRC-Rides/vrc-backend/actions/oidc/customization/sub`
     with `{"use_default":false,"include_claim_keys":["repo","context","job_workflow_ref"]}`.
   - Environment `staging`: variables `AWS_ROLE_ARN` (`arn:aws:iam::830406157030:role/vrcrides-github-infra`),
     `VRC_ACCOUNT_ID`, `SEAL_CERT`; secrets `ALERT_EMAIL`, `DEPLOY_KEY_VRC_BACKEND`, `DEPLOY_KEY_VRC_WEB`
     (private halves of the read-only deploy keys; the public halves are on the two repos).
3. `gh workflow run staging.yml -f task=up`, then add the three A records it prints in GoDaddy DNS for
   vrcrides.com (`staging`, `api.staging`, `mail.staging`, TTL 600). HTTPS starts by itself.
4. `-f task=seed` (demo cars), `-f task=restore-test`, `-f task=status`.

## Day to day: `gh workflow run staging.yml -f task=<task>` (main only)

| Task | Does |
|---|---|
| `check` | What exists in the account (read only) |
| `up` | Creates or updates the stack and installs the latest `main` of both repos. Safe to run again |
| `seed` | Demo cars and accounts; their password is `demo-password` in SSM, not the public demo one |
| `restore-test` | Backup now, copy to S3, restore the S3 copy into a scratch database, compare row counts |
| `status` | Budget, alarms, VM, containers, disk |
| `logins` | The logins, encrypted to `SEAL_CERT` (artifact `sealed`, 1 day) |
| `stop` / `start` | Stops or starts the VM |
| `down` | Removes the stack (`down.sh`); keeps the backup bucket and the disk |
| `vm` | Runs the given shell commands on the VM (`vm.sh`) |

Passwords and keys live only in SSM Parameter Store under `/vrcrides/staging/` in account 830406157030:
`web-password` (website and Mailpit, user `vrc`), `staging-access-key`, `demo-password`, deploy keys and the
optional test keys.

## Keys (optional, later)

Stripe test keys and a Mapbox token are applied on every `up`. Add them by hand with `up.sh` (asks, hidden)
or as SSM SecureStrings `stripe-secret-key`, `stripe-publishable-key`, `mapbox-token`, then `up`. With a
Stripe test key, `up.sh` makes the three test webhooks (`stripe_webhooks.py`). Live keys are refused.

## Scripts

- `up.sh`: refuses any account but VRC Rides and live Stripe keys; stores deploy keys, deploys the stack,
  installs the site through Session Manager and waits for it; prints the DNS records.
- `install-on-vm.sh`: pulls the code, makes passwords once and keeps them, copies keys on every run.
- `vm.sh`, `seal.sh`, `down.sh`: see the tasks above.
- `tests/dry_run.sh`: runs `up.sh` and `install-on-vm.sh` against stand-ins for AWS, GitHub, Docker and
  Stripe. It creates nothing and runs in CI.
