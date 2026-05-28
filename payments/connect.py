"""
Host payout-account onboarding.

Stripe Connect flow (US hosts):
1. Host clicks "Set up payouts" in the web/mobile UI.
2. Frontend POSTs /api/org-payouts/{org_id}/connect_onboarding/.
3. Backend creates a Stripe Express account if one doesn't exist, then a
   one-time AccountLink, and returns its URL.
4. Frontend redirects the user there. Stripe hosts the rest.
5. Stripe sends `account.updated` webhooks; we flip
   stripe_charges_enabled/payouts_enabled/details_submitted accordingly so
   future payment creates can succeed.

Razorpay flow (IN hosts):
- Razorpay's payout-account setup happens out-of-band in their dashboard.
  Host pastes the resulting fund_account_id; we store it. No webhook.
"""

import os
from typing import Optional

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from organizations.models import Organization

from .models import OrganizationPaymentSettings


def _require_stripe_secret() -> str:
    key = os.getenv("STRIPE_SECRET_KEY", "")
    if not key:
        raise ImproperlyConfigured("STRIPE_SECRET_KEY is not configured.")
    return key


def _stripe_module():
    import stripe

    stripe.api_key = _require_stripe_secret()
    return stripe


@transaction.atomic
def start_stripe_connect_onboarding(
    *,
    organization: Organization,
    refresh_url: str,
    return_url: str,
    business_email: Optional[str] = None,
    country: str = "US",
) -> dict:
    """
    Create (or reuse) the Stripe Express account for this organization, then
    return a one-time AccountLink URL the host should be redirected to.

    `refresh_url`: where Stripe sends the user if the link expires.
    `return_url`: where Stripe sends the user after they complete onboarding.
    Both should be HTTPS in production.
    """
    stripe = _stripe_module()
    settings_obj, _ = OrganizationPaymentSettings.objects.select_for_update().get_or_create(
        organization=organization,
    )

    if not settings_obj.stripe_account_id:
        account = stripe.Account.create(
            type="express",
            country=country,
            email=business_email or (organization.owner.email if organization.owner else None),
            capabilities={
                "card_payments": {"requested": True},
                "transfers": {"requested": True},
            },
            metadata={"organization_id": str(organization.id)},
        )
        settings_obj.stripe_account_id = account["id"]
        settings_obj.save(update_fields=["stripe_account_id", "updated_at"])

    link = stripe.AccountLink.create(
        account=settings_obj.stripe_account_id,
        refresh_url=refresh_url,
        return_url=return_url,
        type="account_onboarding",
    )
    return {
        "url": link["url"],
        "expires_at": link.get("expires_at"),
        "stripe_account_id": settings_obj.stripe_account_id,
    }


@transaction.atomic
def apply_stripe_account_update(*, account: dict) -> Optional[OrganizationPaymentSettings]:
    """
    Reconcile local org payment settings with what Stripe says about the
    connected account. Called from the Stripe `account.updated` webhook.
    """
    account_id = account.get("id")
    if not account_id:
        return None
    try:
        settings_obj = OrganizationPaymentSettings.objects.select_for_update().get(
            stripe_account_id=account_id,
        )
    except OrganizationPaymentSettings.DoesNotExist:
        return None
    settings_obj.stripe_charges_enabled = bool(account.get("charges_enabled"))
    settings_obj.stripe_payouts_enabled = bool(account.get("payouts_enabled"))
    settings_obj.stripe_details_submitted = bool(account.get("details_submitted"))
    settings_obj.save(
        update_fields=[
            "stripe_charges_enabled",
            "stripe_payouts_enabled",
            "stripe_details_submitted",
            "updated_at",
        ],
    )
    return settings_obj


@transaction.atomic
def set_razorpay_account_id(
    *,
    organization: Organization,
    razorpay_account_id: str,
) -> OrganizationPaymentSettings:
    """
    Manual Razorpay fund-account assignment (no hosted onboarding URL like
    Stripe Connect). The host registers their bank account in Razorpay's
    dashboard, gets a fa_xxx id, and pastes it here.
    """
    settings_obj, _ = OrganizationPaymentSettings.objects.get_or_create(
        organization=organization,
    )
    settings_obj.razorpay_account_id = razorpay_account_id.strip()
    settings_obj.save(update_fields=["razorpay_account_id", "updated_at"])
    return settings_obj
