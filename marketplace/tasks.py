from celery import shared_task
from django.utils import timezone

from . import services


@shared_task
def expire_offers() -> int:
    return services.expire_offers()


@shared_task
def send_saved_search_alerts() -> int:
    """Email each member about new matches for their saved searches (at most one email per search per run)."""
    from assets.listing import publicly_listed
    from assets.models import Vehicle
    from assets.search import apply_distance, search_vehicles
    from notifications.services import notify

    from rest_framework.exceptions import ValidationError

    from .models import SavedSearch, SaleListing
    from .search import public_listings, search_listings

    sent = 0
    now = timezone.now()
    for saved in SavedSearch.objects.filter(alerts_enabled=True).select_related('user'):
        since = saved.last_alerted_at or saved.created_at
        params = {k: str(v) for k, v in (saved.params or {}).items()}
        if saved.kind == SavedSearch.Kind.RENT:
            if saved.dates_passed():
                continue
            try:  # same availability and distance filters as the search page
                matches = apply_distance(search_vehicles(publicly_listed(Vehicle.objects.all()), params), params)
            except ValidationError:  # a place we no longer know: skip, do not break the run
                continue
            matches = matches.filter(created_at__gt=since)
        else:
            matches = search_listings(public_listings(SaleListing.objects.all()), params).filter(
                status=SaleListing.Status.ACTIVE, published_at__gt=since)
        count = matches.count()
        if count:
            path = '/vehicles' if saved.kind == SavedSearch.Kind.RENT else '/buy'
            notify(user=saved.user, event='saved_search_match',
                   context={'count': count, 'name': saved.name or 'your saved search', 'path': path,
                            'saved_search_id': saved.pk})
            sent += 1
        SavedSearch.objects.filter(pk=saved.pk).update(last_alerted_at=now)
    return sent
