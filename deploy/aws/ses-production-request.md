# Amazon SES production access request (prepared, not sent)

Send only when Srini says so. Where: AWS console, account 830406157030, region us-west-2 →
Amazon SES → Account dashboard → "Request production access" (or CLI below).

**Mail type:** Transactional
**Website URL:** https://vrcrides.com
**Additional contacts:** vrcrides@gmail.com
**Preferred language:** English

**Use case description (paste):**

VRC Rides is a marketplace in the United States and Canada where people rent, buy and sell vintage, classic and
retro cars. We send only transactional email to people who created an account or made a booking with us:
email confirmation and password reset, booking and payment updates (card held, booking confirmed, canceled,
refunded), document review results, trip reminders with pickup times, messages and offers between members,
and payout notices to car owners. We send no marketing or bulk email and never buy or rent lists.

Recipients are only the account holder or the guest who entered their address at checkout. Every email is
triggered by their own action or their booking. Volume at launch is under 1,000 emails a day.

Sending is from no-reply@vrcrides.com with Easy DKIM (2048-bit), a custom MAIL FROM domain (mail.vrcrides.com)
with SPF, and DMARC on vrcrides.com. Bounces and complaints go to an SES configuration set with
suppression for BOUNCE and COMPLAINT and are also delivered through SNS to our API, which stops all further
email to that address. Replies go to vrcrides@gmail.com, which we read daily.

**CLI alternative** (same text):

    aws sesv2 put-account-details --region us-west-2 --production-access-enabled \
      --mail-type TRANSACTIONAL --website-url https://vrcrides.com --contact-language EN \
      --additional-contact-email-addresses vrcrides@gmail.com \
      --use-case-description "<the use case text above>"
