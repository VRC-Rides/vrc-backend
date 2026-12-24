"""
Owner payout-account onboarding (Stripe Accounts v2, US and Canada).

1. Owner clicks "Set up payouts"; frontend POSTs /api/org-payouts/{org_id}/connect_onboarding/.
2. We create the owner's v2 account once (Express dashboard, platform collects fees and carries
   losses, recipient configuration requesting stripe_balance.stripe_transfers), then a v2
   account link, and return its URL. Stripe hosts the rest.
3. Readiness is always re-read from Stripe, never taken from an event payload: when the owner
   returns (POST .../refresh_status/), on v2 account events (their own event destination and
   signing secret), on the v1 `account.updated` event, and on a schedule. Unknown means not ready.

Idempotency: the key is connect-account-<org>-<country>. v2 replays a successful create for the
same key, so after no response (timeout, 409, 5xx) we keep the key and can never get a second
account. Only after a definite refusal (4xx: nothing was created) is a new key (-v1, -v2...) used.

Razorpay flow (IN hosts, legacy): the host pastes a fund_account_id; no webhook.
"""

import logging
from typing import Optional

from django.db import transaction
from django.utils import timezone

from organizations.models import Organization

from .models import OrganizationPaymentSettings

logger = logging.getLogger(__name__)

SUPPORTED_CONNECT_COUNTRIES = ('US', 'CA')
PLATFORM_REFUSALS = {'account_creation_losses_collector_unavailable'}
UNAVAILABLE_MESSAGE = 'Payout setup is temporarily unavailable'


class PayoutSetupUnavailable(Exception):
    """Stripe refused owner accounts for a platform reason (not the owner's fault)."""


class PayoutSetupFailed(Exception):
    """Stripe did not create the account or link this time; the owner can try again."""


def _gateway():
    from .services import _get_gateway_adapter

    return _get_gateway_adapter('stripe')


def account_key(organization_id, country: str, version: int) -> str:
    key = f'connect-account-{organization_id}-{country}'
    return f'{key}-v{version}' if version else key


def _error_code(exc: Exception) -> str | None:
    """Stripe's error code. The SDK fills .code only for some statuses, so read the body too."""
    code = getattr(exc, 'code', None)
    if not code:
        body = getattr(exc, 'json_body', None) or {}
        code = (body.get('error') or {}).get('code') if isinstance(body, dict) else None
    if not code:
        code = getattr(getattr(exc, 'error', None), 'code', None)
    return code


def _definite_refusal(exc: Exception) -> bool:
    """Stripe answered 4xx: nothing was created. Timeouts, 409 (same key still running) and 5xx
    may have created the account, so those keep the key (v2 then returns that same account).
    An idempotency error means the key already belongs to a request (perhaps a created account):
    never move to a new key on it."""
    import stripe

    if isinstance(exc, stripe.IdempotencyError) or _error_code(exc) == 'idempotency_key_in_use':
        return False
    body_type = ((getattr(exc, 'json_body', None) or {}).get('error') or {}).get('type') \
        if isinstance(getattr(exc, 'json_body', None), dict) else None
    if body_type == 'idempotency_error':
        return False
    status = getattr(exc, 'http_status', None)
    return status is not None and 400 <= status < 500 and status != 409


def _record_platform_refusal(settings_obj, code: str, request_id: str | None) -> None:
    """Show "temporarily unavailable" and alert admins once per outage (24h), not per owner."""
    from .services import alert_admins

    since = timezone.now() - timezone.timedelta(hours=24)
    already = OrganizationPaymentSettings.objects.filter(
        stripe_onboarding_blocked=code, stripe_onboarding_blocked_at__gte=since).exists()
    settings_obj.stripe_onboarding_blocked = code
    settings_obj.stripe_onboarding_blocked_at = timezone.now()
    settings_obj.save(update_fields=['stripe_onboarding_blocked', 'stripe_onboarding_blocked_at', 'updated_at'])
    if not already:
        try:
            with transaction.atomic():  # an alert failure must never turn this into a 500
                _alert_refusal(alert_admins, code, request_id)
        except Exception:  # noqa: BLE001
            logger.exception('Could not alert admins about the Stripe refusal %s', code)


def _alert_refusal(alert_admins, code: str, request_id: str | None) -> None:
    alert_admins('Owner payout setup refused by Stripe',
                 f'Stripe refused to create an owner account: code={code}, request_id={request_id}. '
                 f'Owners see "{UNAVAILABLE_MESSAGE}". Fix the Connect platform settings in the Stripe '
                 f'Dashboard, then run `python manage.py stripe_connect_check`.',
                 code=code, request_id=request_id or '')


def _ensure_account(*, organization: Organization, country: str, email: str) -> OrganizationPaymentSettings:
    OrganizationPaymentSettings.objects.get_or_create(organization=organization)
    failure = None
    with transaction.atomic():
        # The row lock makes double clicks and parallel requests wait for one create.
        settings_obj = OrganizationPaymentSettings.objects.select_for_update().get(organization=organization)
        if settings_obj.stripe_account_id:
            return settings_obj
        version = settings_obj.stripe_account_key_version
        try:
            account = _gateway().create_connected_account(
                country=country, email=email, organization_id=organization.id,
                idempotency_key=account_key(organization.id, country, version))
        except Exception as exc:  # noqa: BLE001 - classified below; never a 500 for the owner
            failure = exc
            if _definite_refusal(exc):
                settings_obj.stripe_account_key_version = version + 1
                settings_obj.save(update_fields=['stripe_account_key_version', 'updated_at'])
            code = _error_code(exc)
            if code in PLATFORM_REFUSALS:
                _record_platform_refusal(settings_obj, code, getattr(exc, 'request_id', None))
        else:
            settings_obj.stripe_account_id = account['id']
            settings_obj.stripe_account_country = country
            settings_obj.preferred_currency = 'CAD' if country == 'CA' else 'USD'
            settings_obj.save(update_fields=['stripe_account_id', 'stripe_account_country', 'preferred_currency',
                                             'updated_at'])
            # Stripe accepts accounts again: nobody is blocked any more.
            OrganizationPaymentSettings.objects.exclude(stripe_onboarding_blocked='').update(
                stripe_onboarding_blocked='', stripe_onboarding_blocked_at=None)
            return settings_obj
    logger.warning('Owner account create failed for org %s: %s (code=%s, request_id=%s)', organization.id,
                   type(failure).__name__, _error_code(failure), getattr(failure, 'request_id', None))
    if _error_code(failure) in PLATFORM_REFUSALS:
        raise PayoutSetupUnavailable(UNAVAILABLE_MESSAGE) from failure
    raise PayoutSetupFailed('Payout setup failed. Please try again in a few minutes.') from failure


def start_stripe_connect_onboarding(
    *,
    organization: Organization,
    refresh_url: str,
    return_url: str,
    country: Optional[str] = None,
) -> dict:
    """
    Create (or reuse) the owner's v2 account, then return a one-time account link URL. The
    account country is the organization's country (US or CA); it cannot change later.
    """
    country = (country or organization.country or 'US').upper()
    if country not in SUPPORTED_CONNECT_COUNTRIES:
        raise ValueError('Payouts are available for owners in the United States and Canada only.')
    # Always the organization owner's email: the same key must always carry the same parameters
    # (Stripe refuses a reused key with different ones), whichever manager clicks.
    email = (organization.owner.email if organization.owner else '') or ''
    if not email:
        raise ValueError('Add an email address to your account before setting up payouts.')
    settings_obj = _ensure_account(organization=organization, country=country, email=email)
    use_case = 'account_update' if settings_obj.stripe_details_submitted else 'account_onboarding'
    try:
        link = _gateway().create_account_link(account_id=settings_obj.stripe_account_id, refresh_url=refresh_url,
                                              return_url=return_url, use_case=use_case)
    except Exception as exc:  # noqa: BLE001 - the account is saved; the owner just asks again
        logger.warning('Account link failed for org %s: %s', organization.id, type(exc).__name__)
        raise PayoutSetupFailed('Payout setup failed. Please try again in a few minutes.') from exc
    return {
        'url': link['url'],
        'expires_at': link.get('expires_at'),
        'stripe_account_id': settings_obj.stripe_account_id,
        'country': settings_obj.stripe_account_country or country,
    }


@transaction.atomic
def apply_stripe_account_update(*, account: dict) -> Optional[OrganizationPaymentSettings]:
    """Store readiness read from Stripe (StripeGateway.retrieve_account). Unknown is not ready."""
    account_id = account.get('id')
    if not account_id:
        return None
    settings_obj = OrganizationPaymentSettings.objects.select_for_update().filter(stripe_account_id=account_id).first()
    if settings_obj is None:
        return None
    req_status = account.get('requirements_status')
    due = list(account.get('requirements_due') or [])
    settings_obj.stripe_charges_enabled = False  # owners never charge; the platform does
    settings_obj.stripe_transfers_active = account.get('transfers') == 'active'
    settings_obj.stripe_payouts_enabled = account.get('payouts') == 'active'
    settings_obj.stripe_details_submitted = req_status is not None and not due
    settings_obj.stripe_requirements_status = req_status or ''
    settings_obj.stripe_requirements_due = due
    settings_obj.stripe_action_needed = bool(due) and (req_status == 'past_due' or bool(account.get('requirements_errors'))
                                                       or account.get('transfers') == 'restricted')
    settings_obj.stripe_status_checked_at = timezone.now()
    settings_obj.save(update_fields=[
        'stripe_charges_enabled', 'stripe_transfers_active', 'stripe_payouts_enabled', 'stripe_details_submitted',
        'stripe_requirements_status', 'stripe_requirements_due', 'stripe_action_needed', 'stripe_status_checked_at',
        'updated_at'])
    return settings_obj


def refresh_stripe_account(account_id: str) -> Optional[OrganizationPaymentSettings]:
    """Re-read one owner account from Stripe. Raises on Stripe errors (callers decide)."""
    if not account_id or not OrganizationPaymentSettings.objects.filter(stripe_account_id=account_id).exists():
        return None
    try:
        account = _gateway().retrieve_account(account_id)
    except Exception as exc:  # noqa: BLE001
        if getattr(exc, 'http_status', None) != 404:
            raise
        # Gone at Stripe (or not readable as v2): not ready, and stop events retrying for days.
        logger.warning('Stripe account %s not found; marking not ready', account_id)
        account = {'id': account_id, 'transfers': None, 'payouts': None, 'requirements_status': None,
                   'requirements_due': [], 'requirements_errors': False}
    return apply_stripe_account_update(account=account)


def refresh_connect_accounts(*, only_due: bool = False) -> dict:
    """Re-read owners from Stripe. only_due (the schedule): owners not ready yet, or not checked
    in 24h. A failed read keeps the last known state and is counted."""
    from django.db.models import Q

    queryset = OrganizationPaymentSettings.objects.exclude(stripe_account_id='')
    if only_due:
        stale = timezone.now() - timezone.timedelta(hours=24)
        not_ready = (Q(stripe_payouts_enabled=False) | Q(stripe_details_submitted=False)
                     | Q(stripe_transfers_active=False))
        queryset = queryset.filter(not_ready | Q(stripe_status_checked_at__isnull=True)
                                   | Q(stripe_status_checked_at__lt=stale))
    counts = {'ready': 0, 'not_ready': 0, 'failed': 0}
    for account_id, org_id in queryset.values_list('stripe_account_id', 'organization_id'):
        try:
            updated = refresh_stripe_account(account_id)
        except Exception as exc:  # noqa: BLE001 - report and continue
            logger.warning('Could not refresh Stripe account for org %s: %s', org_id, type(exc).__name__)
            counts['failed'] += 1
            continue
        counts['ready' if updated and updated.payouts_ready else 'not_ready'] += 1
    return counts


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

