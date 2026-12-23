"""
Host payout-account onboarding.

Stripe Connect flow (US and Canadian owners, Express accounts):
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

from typing import Optional

from django.db import transaction

from organizations.models import Organization

from .models import OrganizationPaymentSettings


SUPPORTED_CONNECT_COUNTRIES = ('US', 'CA')


def _gateway():
    from .services import _get_gateway_adapter

    return _get_gateway_adapter('stripe')


@transaction.atomic
def start_stripe_connect_onboarding(
    *,
    organization: Organization,
    refresh_url: str,
    return_url: str,
    business_email: Optional[str] = None,
    country: Optional[str] = None,
) -> dict:
    """
    Create (or reuse) the Stripe Express account for this organization, then
    return a one-time AccountLink URL. The account country is the organization's
    country (US or CA); it cannot change once the account exists.
    """
    country = (country or organization.country or 'US').upper()
    if country not in SUPPORTED_CONNECT_COUNTRIES:
        raise ValueError('Payouts are available for owners in the United States and Canada only.')
    gateway = _gateway()
    settings_obj, _ = OrganizationPaymentSettings.objects.select_for_update().get_or_create(
        organization=organization,
    )
    if not settings_obj.stripe_account_id:
        account = gateway.create_connected_account(
            country=country,
            email=business_email or (organization.owner.email if organization.owner else None),
            organization_id=organization.id,
        )
        settings_obj.stripe_account_id = account['id']
        settings_obj.stripe_account_country = country
        settings_obj.preferred_currency = 'CAD' if country == 'CA' else 'USD'
        settings_obj.save(update_fields=['stripe_account_id', 'stripe_account_country', 'preferred_currency', 'updated_at'])

    link = gateway.create_account_link(
        account_id=settings_obj.stripe_account_id, refresh_url=refresh_url, return_url=return_url
    )
    return {
        'url': link['url'],
        'expires_at': link.get('expires_at'),
        'stripe_account_id': settings_obj.stripe_account_id,
        'country': settings_obj.stripe_account_country or country,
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
    # Owners only receive transfers, so the transfers capability must be active.
    settings_obj.stripe_transfers_active = (account.get("capabilities") or {}).get("transfers") == "active"
    settings_obj.save(
        update_fields=[
            "stripe_charges_enabled",
            "stripe_payouts_enabled",
            "stripe_details_submitted",
            "stripe_transfers_active",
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
