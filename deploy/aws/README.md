# Private test site on AWS: plan (nothing is created until you say yes)

A password-protected copy of VRC Rides at `staging.vrcrides.com` for testing with test keys only.
It follows the DeepTrics setup: its own AWS member account (like NivasGo and BhojanGo), DNS in GoDaddy.
Region: us-west-2 (Oregon), where BhojanGo US already runs.

## What gets created

In the new **VRC Rides** AWS member account, by one CloudFormation stack (`staging-stack.yml`):

| Item | Why |
|---|---|
| 1 VM, t3.medium (2 vCPU, 4 GB), 40 GB encrypted disk | Runs the whole site: website, API, worker, database, Redis, Caddy (HTTPS) and Mailpit |
| 1 fixed public address | The three DNS names point at it |
| Firewall: ports 80 and 443 only | No SSH. You get a shell through AWS Session Manager |
| Private S3 bucket, 30 days of nightly database copies | A copy of the database off the VM |
| Daily disk snapshot, 7 kept | Restores photos and documents too |
| Alarm that restarts the VM on hardware failure, emails you | |
| Budget alert at 80 % of $60 a month | Emails you before costs surprise you |

Two read-only deploy keys on the `vrc-backend` and `vrc-web` repos, so the VM can pull the code.
Test emails stay on the VM (Mailpit at `mail.staging.vrcrides.com`, same password); none reach real people,
so SES is not needed yet.

## Monthly cost (estimate, on-demand list prices)

| Item | About |
|---|---|
| VM t3.medium, all month | $30 |
| 40 GB disk | $3 |
| Public address | $4 |
| Snapshots and backup bucket | $1–2 |
| Alarm, budget, data out (first 100 GB free) | under $1 |
| **Total** | **about $40 a month** |

Stopping the VM when unused leaves about $10 (disk, address, snapshots). Check the AWS pricing calculator
before you start; prices change.

## What only you can do

1. In the AWS Organization (management account): create the member account **VRC Rides** (name the root
   email as you did for the other products) and note its 12-digit id. Add an `AWS_PROFILE=vrcrides`
   sign-in on your computer for it (for example through the `OrganizationAccountAccessRole`).
2. Confirm `vrcrides.com` is ours and its DNS is in GoDaddy.
3. Optional, so payment works on the test site: Stripe **test-mode** keys from the DeepTrics LLC Stripe
   account. Without them the site runs, but payment does not. They can be added later (see below).
4. Run, from `vrc-backend/deploy/aws`:
   `AWS_PROFILE=vrcrides VRC_ACCOUNT_ID=<id> ALERT_EMAIL=<your email> ./up.sh`
   It asks for the optional keys (hidden input, stored encrypted in AWS, never in git), creates
   everything above, installs the site and prints the three DNS records.
5. Add the three A records in GoDaddy (`staging`, `api.staging`, `mail.staging`). HTTPS starts by itself.
6. Create the first admin, as printed by the script, then follow `deploy/staging/CHECKLIST.md`
   from "Check it is private and safe".

## Everything else is scripted

- `up.sh`: refuses to run in any account but VRC Rides, refuses live Stripe keys, creates the deploy keys,
  the stack, installs the site through Session Manager. Safe to run again.
- Stripe webhooks: the site needs three (platform events, connected-account events, Accounts v2 thin
  events). With a test key, `up.sh` creates all three in Stripe test mode (`stripe_webhooks.py`) and stores
  their signing secrets in SSM. A new Stripe key makes them again; old copies are removed first.
- `install-on-vm.sh`: pulls the code, makes the passwords once and keeps them (database, website password,
  Django secret, access key), and copies the Stripe and map keys from SSM on **every** run.
- Add or change keys later: run `up.sh` again. Missing keys are asked for; `CHANGE_KEYS=1 ./up.sh` asks for
  all of them (Enter keeps the stored one). The site is rebuilt with the new keys; data and passwords stay.
- `tests/dry_run.sh`: runs `up.sh` and `install-on-vm.sh` against stand-ins for AWS, GitHub, Docker and
  Stripe (a first install, a second run with new keys, a key change, a live key, a wrong account). It
  creates nothing and runs in CI.
- `down.sh`: removes the stack; keeps the backup bucket and the disk.
