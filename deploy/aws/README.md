# QA test site on AWS (qa.vrcrides.com)

Website **https://qa.vrcrides.com**, API **https://api.qa.vrcrides.com**, test mailbox
**https://qa.vrcrides.com/mail/** (its own password, user `vrc`). DeepTrics test sites are always `qa.<domain>` and
`api.qa.<domain>`. Internal names (stack `vrcrides-staging`, SSM `/vrcrides/staging/*`, roles, the
`staging` GitHub environment and workflow) keep "staging": the CloudShell bootstrap depends on them.

An open copy of VRC Rides for testing, like the other DeepTrics QA sites: anyone can browse and sign up,
admin pages need an admin login, private documents stay private, search engines are blocked and only
Stripe test keys are allowed. It sends no real emails: they land in the test mailbox, and new accounts
are confirmed at sign-up (`QA_AUTO_VERIFY_EMAIL`). Alerts and budget emails go to vrcrides@gmail.com.
It runs in the VRC Rides AWS member
account **830406157030**, region us-west-2 (Oregon). It follows the DeepTrics setup: own member account,
access through a GitHub OIDC role made by a one-time StackSet from the management account (the NivasGo
and BhojanGo method), DNS by hand in GoDaddy. No AWS key exists on any PC, server or in GitHub.

## What gets created

`staging-stack.yml` (CloudFormation stack `vrcrides-staging`):

| Item | Why |
|---|---|
| 1 VM, t4g.medium Spot (2 vCPU, 4 GB, arm64), 30 GB encrypted disk | Runs the whole site: website, API, worker, database, Redis, Caddy (HTTPS) and Mailpit |
| 1 fixed public address (44.228.193.113) | The two DNS names point at it |
| Firewall: ports 80 and 443 only | No SSH; commands go through Session Manager |
| Private S3 bucket, 30 days of nightly database copies | A copy of the database off the VM |
| Daily disk snapshot, 7 kept | Restores photos and documents too |
| Alarm "VM failed its system check", emails the alert address | |
| Budget `vrcrides-qa-monthly`: email at 80 % of $20 and when the forecast passes $20 | |

Deploy keys are disabled in the VRC-Rides org, so the VM gets the code from the bucket
`vrcrides-source-830406157030` (`up.sh` uploads vrc-backend; vrc-web's `staging-source` workflow uploads
vrc-web). Test emails stay on the VM (Mailpit at `https://qa.vrcrides.com/mail/`, its own password); none
reach real people.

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
     `VRC_ACCOUNT_ID`, `SEAL_CERT`; secret `ALERT_EMAIL`. vrc-web: variable `STAGING_SOURCE_ENABLED=true`.
3. `gh workflow run staging.yml -f task=up`, then add the two A records it prints in GoDaddy DNS for
   vrcrides.com (`qa`, `api.qa`, TTL 600). HTTPS starts by itself. A VM installed under older names
   is moved to the current ones by the next `up` (passwords and data kept).
4. `-f task=seed` (demo cars), `-f task=restore-test`, `-f task=status`.

## Day to day: `gh workflow run staging.yml -f task=<task>` (main only)

| Task | Does |
|---|---|
| `check` | What exists in the account (read only) |
| `up` | Creates or updates the stack and installs the latest `main` of both repos. Safe to run again |
| `seed` | Demo cars and accounts; their password is `demo-password` in SSM, not the public demo one |
| `restore-test` | Backup now, copy to S3, restore the S3 copy into a scratch database, compare row counts |
| `status` | Budget, alarms, VM, containers, disk |
| `stop` / `start` | Stops or starts the VM |
| `down` | Removes the stack (`down.sh`); keeps the backup bucket and the disk |
| `vm` | Runs the given shell commands on the VM (`vm.sh`) |

Passwords and keys live only in SSM Parameter Store under `/vrcrides/staging/` in account 830406157030:
`web-password` (the test mailbox, user `vrc`), `demo-password`, deploy keys and the
optional test keys.

## Keys (optional, later)

Stripe test keys and a Mapbox token are applied on every `up`. Add them by hand with `up.sh` (asks, hidden)
or as SSM SecureStrings `stripe-secret-key`, `stripe-publishable-key`, `mapbox-token`, then `up`. With a
Stripe test key, `up.sh` makes the three test webhooks (`stripe_webhooks.py`). Live keys are refused.

## Scripts

- `up.sh`: refuses any account but VRC Rides and live Stripe keys; stores deploy keys, deploys the stack,
  installs the site through Session Manager and waits for it; prints the DNS records.
- `install-on-vm.sh`: pulls the code, makes passwords once and keeps them, copies keys on every run.
- `vm.sh`, `down.sh`: see the tasks above.
- Logins: never uploaded or printed (the repositories may be public). The QA accounts' passwords are made on
  Srini's PC, kept in `VRCRides_QA_Logins.txt` there, and sent as environment secrets `QA_<ROLE>_PASSWORD`; task
  `up` stores them in SSM. Server ids and addresses are masked in the logs.
- `tests/dry_run.sh`: runs `up.sh` and `install-on-vm.sh` against stand-ins for AWS, GitHub, Docker and
  Stripe. It creates nothing and runs in CI.
