"""Search filters shared by the public search endpoints and saved-search alerts."""

from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date

SORTS = {
    'price': 'daily_rate', '-price': '-daily_rate', 'year': 'year', '-year': '-year', 'newest': '-created_at',
}


def _decimal(value):
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def search_vehicles(queryset, p):
    """Public rental search filters (also used by saved-search alerts). `p` is a dict-like of strings."""
    city = ' '.join(p.get('city', '').split())
    if city:
        queryset = queryset.filter(city__iexact=city)
    for key in ('country', 'state', 'era', 'transmission', 'drive_mode', 'make'):
        value = p.get(key, '').strip()
        if value:
            queryset = queryset.filter(**{f'{key}__iexact': value})
    q = p.get('q', '').strip()
    if q:
        queryset = queryset.filter(
            Q(make__icontains=q) | Q(model__icontains=q) | Q(name__icontains=q) | Q(city__icontains=q)
        )
    if _int(p.get('year_min')):
        queryset = queryset.filter(year__gte=_int(p.get('year_min')))
    if _int(p.get('year_max')):
        queryset = queryset.filter(year__lte=_int(p.get('year_max')))
    if _decimal(p.get('price_min')) is not None:
        queryset = queryset.filter(daily_rate__gte=_decimal(p.get('price_min')))
    if _decimal(p.get('price_max')) is not None:
        queryset = queryset.filter(daily_rate__lte=_decimal(p.get('price_max')))
    if p.get('instant_book') in ('1', 'true'):
        queryset = queryset.filter(instant_book=True)

    start = parse_date((p.get('start_date') or '').strip())
    end = parse_date((p.get('end_date') or '').strip())
    if start and end and start <= end:
        start_dt = timezone.make_aware(datetime.combine(start, time.min))
        end_dt = timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min))
        from bookings.models import BlockedDate, Booking

        busy = Booking.objects.filter(
            status__in=Booking.HOLDING_STATUSES, start_at__lt=end_dt, end_at__gt=start_dt
        ).values('vehicle_id')
        blocked = BlockedDate.objects.filter(start_date__lte=end, end_date__gte=start).values('vehicle_id')
        queryset = queryset.exclude(pk__in=busy).exclude(pk__in=blocked)
    return queryset.order_by(SORTS.get(p.get('sort', ''), '-created_at'), '-id').distinct()

