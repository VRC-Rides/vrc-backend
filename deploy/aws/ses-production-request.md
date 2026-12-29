# Amazon SES production access request

Srini said yes on 29 Dec 2026. Sent by `gh workflow run staging.yml -R VRC-Rides/vrc-backend -f task=ses-request`
(account 830406157030, us-west-2). Running it again only prints the review status.

**Mail type:** Transactional
**Website URL:** https://vrcrides.com
**Additional contacts:** vrcrides@gmail.com
**Preferred language:** English

**Use case description:** the text in `deploy/aws/ses-use-case.txt` (the request sends that file).

**CLI alternative** (same text):

    aws sesv2 put-account-details --region us-west-2 --production-access-enabled \
      --mail-type TRANSACTIONAL --website-url https://vrcrides.com --contact-language EN \
      --additional-contact-email-addresses vrcrides@gmail.com \
      --use-case-description "$(cat deploy/aws/ses-use-case.txt)"
