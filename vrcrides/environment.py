"""Environment rules checked at start-up (ENVIRONMENT = development | staging | production)."""

from django.core.exceptions import ImproperlyConfigured


def check_environment(*, environment: str, stripe_secret_key: str, stripe_publishable_key: str,
                      staging_access_key: str, debug: bool) -> None:
    """Staging must be private, run with DEBUG off and use Stripe TEST keys only. Refuse to start otherwise."""
    if (environment or '').lower() != 'staging':
        return
    if (stripe_secret_key or '').startswith(('sk_live_', 'rk_live_')) or (stripe_publishable_key or '').startswith(
            'pk_live_'):
        raise ImproperlyConfigured('Staging must use Stripe test keys (sk_test_/pk_test_), never live keys.')
    if not staging_access_key:
        raise ImproperlyConfigured('Staging is private: set STAGING_ACCESS_KEY.')
    if debug:
        raise ImproperlyConfigured('Staging runs with DEBUG=False.')
