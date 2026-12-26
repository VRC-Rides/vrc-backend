from django.core.checks import Error, register

from .demo import DEMO_EMAIL_DOMAIN, is_live_site


@register('vrcrides', deploy=False)
def no_demo_accounts_on_live_site(app_configs=None, databases=None, **kwargs):
    """Stops a production release while demo accounts exist (they have known passwords)."""
    if not is_live_site() or not databases:
        return []
    from django.db.utils import DatabaseError

    from accounts.models import User

    try:
        count = User.objects.filter(email__iendswith=DEMO_EMAIL_DOMAIN).count()
    except DatabaseError:  # tables not created yet (first migrate)
        return []
    if not count:
        return []
    return [Error(
        f'{count} demo account(s) on {DEMO_EMAIL_DOMAIN} exist in a production database.',
        hint='Demo data belongs on test sites only. Delete these accounts and their cars before going live.',
        id='vrcrides.E101',
    )]
