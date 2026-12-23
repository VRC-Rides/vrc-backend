"""Filters for the public "Buy" search (also used by saved-search alerts)."""

from django.db.models import Q

from assets.search import _decimal, _int

from .models import SaleListing

SORTS = {'price': 'asking_price', '-price': '-asking_price', 'year': 'year', '-year': '-year',
         'newest': '-published_at'}


def public_listings(queryset=None):
    queryset = queryset if queryset is not None else SaleListing.objects.all()
    return queryset.filter(status__in=[SaleListing.Status.ACTIVE, SaleListing.Status.UNDER_OFFER])


def search_listings(queryset, p):
    for key in ('country', 'state', 'era', 'make', 'transmission', 'title_status'):
        value = (p.get(key) or '').strip()
        if value:
            queryset = queryset.filter(**{f'{key}__iexact': value})
    city = ' '.join((p.get('city') or '').split())
    if city:
        queryset = queryset.filter(city__iexact=city)
    q = (p.get('q') or '').strip()
    if q:
        queryset = queryset.filter(Q(make__icontains=q) | Q(model__icontains=q) | Q(title__icontains=q)
                                   | Q(city__icontains=q))
    if _int(p.get('year_min')):
        queryset = queryset.filter(year__gte=_int(p.get('year_min')))
    if _int(p.get('year_max')):
        queryset = queryset.filter(year__lte=_int(p.get('year_max')))
    if _decimal(p.get('price_min')) is not None:
        queryset = queryset.filter(asking_price__gte=_decimal(p.get('price_min')))
    if _decimal(p.get('price_max')) is not None:
        queryset = queryset.filter(asking_price__lte=_decimal(p.get('price_max')))
    if p.get('status') == 'active':
        queryset = queryset.filter(status=SaleListing.Status.ACTIVE)
    return queryset.order_by(SORTS.get(p.get('sort', ''), '-published_at'), '-id')
