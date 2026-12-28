"""Environment rules checked at start-up (ENVIRONMENT = development | staging | production)."""

from django.core.exceptions import ImproperlyConfigured


def check_environment(*, environment: str, stripe_secret_key: str, stripe_publishable_key: str,
                      debug: bool, auto_verify_email: bool = False, qa_tools: bool = False) -> None:
    """Refuse to start with an unsafe mix of settings.

    - Only staging and development may confirm new accounts automatically (QA_AUTO_VERIFY_EMAIL is for the QA site,
      which sends no real emails). The same goes for QA_TOOLS (sample documents approved automatically and a
      "Test payment, no real money" step).
    - Staging (the QA site, open to everyone like the other DeepTrics QA sites) runs with DEBUG off
      and Stripe TEST keys only. An access key (STAGING_ACCESS_KEY) is optional.
    """
    env = (environment or '').lower()
    # Allow-list: a mistyped ENVIRONMENT (prod, live, empty) never confirms accounts automatically.
    if auto_verify_email and env not in ('staging', 'development'):
        raise ImproperlyConfigured('QA_AUTO_VERIFY_EMAIL is for test sites only, never production.')
    if qa_tools and env not in ('staging', 'development'):
        raise ImproperlyConfigured('QA_TOOLS (sample documents, test payments) is for test sites only, never production.')
    if env != 'staging':
        return
    if (stripe_secret_key or '').startswith(('sk_live_', 'rk_live_')) or (stripe_publishable_key or '').startswith(
            'pk_live_'):
        raise ImproperlyConfigured('Staging must use Stripe test keys (sk_test_/pk_test_), never live keys.')
    if debug:
        raise ImproperlyConfigured('Staging runs with DEBUG=False.')
