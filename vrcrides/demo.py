"""Demo data must never show on a live site.

The demo seed (seed_demo_data) creates accounts on example.com, a domain reserved for examples that
cannot receive email, so no real member can have one. In production those accounts' cars and sale
listings are hidden, and the release check (run by `migrate` on every release) fails while they exist.
"""
from django.conf import settings

DEMO_EMAIL_DOMAIN = '@example.com'


def is_live_site() -> bool:
    return getattr(settings, 'ENVIRONMENT', 'production') == 'production'


def hide_demo(queryset, owner_path='organization__owner__email'):
    """On a live site, leave out rows owned by demo accounts. Test sites keep them."""
    if not is_live_site():
        return queryset
    return queryset.exclude(**{f'{owner_path}__iendswith': DEMO_EMAIL_DOMAIN})
