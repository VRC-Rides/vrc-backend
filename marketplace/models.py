"""
Buy and sell (lead generation only). VRC Rides takes no payment, holds no
escrow and charges no listing fee: buyer and seller complete the sale
themselves. Accepting an offer shares contact details between the two.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from assets.search_terms import proper_make
from vrcrides.geo import currency_for_country, era_for_year
from vrcrides.storage import private_storage, private_upload_to


def sale_image_upload_to(instance, filename):
    import os
    import uuid

    from vrcrides.storage import safe_extension

    ext = safe_extension(filename) or '.jpg'
    return f'sale-listings/{instance.listing_id}/{uuid.uuid4().hex}{ext}'


class SaleListing(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ACTIVE = 'active', 'Active'
        UNDER_OFFER = 'under_offer', 'Under offer'
        SOLD = 'sold', 'Sold'
        WITHDRAWN = 'withdrawn', 'Withdrawn'

    class TitleStatus(models.TextChoices):
        CLEAN = 'clean', 'Clean'
        REBUILT = 'rebuilt', 'Rebuilt / restored'
        SALVAGE = 'salvage', 'Salvage'
        BONDED = 'bonded', 'Bonded'
        NONE = 'none', 'No title / bill of sale only'
        OTHER = 'other', 'Other'

    organization = models.ForeignKey('organizations.Organization', on_delete=models.CASCADE,
                                     related_name='sale_listings')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   related_name='+')
    vehicle = models.ForeignKey('assets.Vehicle', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='sale_listings')
    title = models.CharField(max_length=160, blank=True)
    year = models.PositiveIntegerField()
    make = models.CharField(max_length=60)
    model = models.CharField(max_length=60)
    trim = models.CharField(max_length=60, blank=True)
    era = models.CharField(max_length=10, blank=True)
    description = models.TextField(blank=True)
    mileage = models.PositiveIntegerField(null=True, blank=True)
    distance_unit = models.CharField(max_length=2, default='mi')
    transmission = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=2, default='US')
    state = models.CharField(max_length=4, blank=True)
    city = models.CharField(max_length=80, blank=True)
    # The car's own time zone, from where it is (vrcrides/place_zones.py); every deadline on it uses this.
    timezone = models.CharField(max_length=64, blank=True)
    asking_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    negotiable = models.BooleanField(default=True)
    vin = models.CharField(max_length=32, blank=True)  # masked publicly
    title_status = models.CharField(max_length=10, choices=TitleStatus.choices, default=TitleStatus.CLEAN)
    condition_report = models.TextField(blank=True)
    service_history = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    # Hidden by an admin (with the reason shown to the seller); restored by an admin.
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_reason = models.TextField(blank=True, default='')
    published_at = models.DateTimeField(null=True, blank=True)
    sold_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-published_at', '-id']
        indexes = [models.Index(fields=['status', 'country'], name='sale_status_country_idx')]
        constraints = [
            # One open listing per linked car.
            models.UniqueConstraint(
                fields=['vehicle'], name='one_open_sale_listing_per_vehicle',
                condition=Q(vehicle__isnull=False) & Q(status__in=['draft', 'active', 'under_offer']),
            ),
            models.CheckConstraint(condition=Q(asking_price__gte=0), name='sale_price_not_negative'),
        ]

    def __str__(self) -> str:
        return f'SaleListing<{self.id}:{self.year} {self.make} {self.model}:{self.status}>'

    def save(self, *args, **kwargs):
        self.country = (self.country or 'US').upper()
        self.currency = currency_for_country(self.country)
        self.make = proper_make(self.make)
        self.era = era_for_year(self.year) or ''
        if not self.title:
            self.title = f'{self.year} {self.make} {self.model}'.strip()
        self.timezone = self.place_timezone()
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            kwargs['update_fields'] = set(update_fields) | {'country', 'currency', 'era', 'title', 'timezone'}
        super().save(*args, **kwargs)

    def place_timezone(self) -> str:
        """The zone of the car's own place: its town and state (and the linked car's position when it is the same
        town), never a country default when the state is known."""
        from vrcrides.place_zones import timezone_for_place

        lat = lng = None
        vehicle = self.vehicle if self.vehicle_id else None
        if vehicle is not None and (vehicle.city or '').strip().lower() == (self.city or '').strip().lower():
            lat, lng = vehicle.approx_latitude, vehicle.approx_longitude
        return timezone_for_place(self.country, self.state, self.city, lat, lng)

    @property
    def masked_vin(self) -> str:
        vin = self.vin or ''
        return ('•' * max(0, len(vin) - 4)) + vin[-4:] if vin else ''


class SaleListingImage(models.Model):
    listing = models.ForeignKey(SaleListing, on_delete=models.CASCADE, related_name='images')
    image = models.FileField(upload_to=sale_image_upload_to)
    # Smaller WebP copies, {"480": name, ...}; see vrcrides/imaging.py.
    versions = models.JSONField(default=dict, blank=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']


class SaleDocument(models.Model):
    """Private paperwork (title, inspection, receipts). Shared only with a buyer whose offer was accepted."""

    class Kind(models.TextChoices):
        TITLE = 'title', 'Title'
        INSPECTION = 'inspection', 'Inspection report'
        SERVICE = 'service', 'Service records'
        OTHER = 'other', 'Other'

    listing = models.ForeignKey(SaleListing, on_delete=models.CASCADE, related_name='documents')
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.OTHER)
    label = models.CharField(max_length=120, blank=True)
    file = models.FileField(storage=private_storage, upload_to=private_upload_to('sale-docs'))
    created_at = models.DateTimeField(auto_now_add=True)


class Offer(models.Model):
    """An offer from a buyer, or a seller's counter to one (`parent` points at the countered offer)."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        COUNTERED = 'countered', 'Countered'
        ACCEPTED = 'accepted', 'Accepted'
        DECLINED = 'declined', 'Declined'
        WITHDRAWN = 'withdrawn', 'Withdrawn'
        EXPIRED = 'expired', 'Expired'
        CANCELLED = 'cancelled', 'Canceled (deal fell through)'

    class Party(models.TextChoices):
        BUYER = 'buyer', 'Buyer'
        SELLER = 'seller', 'Seller'

    listing = models.ForeignKey(SaleListing, on_delete=models.CASCADE, related_name='offers')
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='offers_made')
    made_by = models.CharField(max_length=6, choices=Party.choices, default=Party.BUYER)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='counters')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    message = models.TextField(blank=True, max_length=2000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField()
    responded_at = models.DateTimeField(null=True, blank=True)
    # Why an accepted deal ended (the seller reopened the listing); shown to the buyer.
    closed_reason = models.TextField(blank=True, max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'expires_at'], name='offer_status_expires_idx')]
        constraints = [
            models.UniqueConstraint(fields=['listing'], condition=Q(status='accepted'),
                                    name='one_accepted_offer_per_listing'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='offer_amount_positive'),
        ]

    def __str__(self) -> str:
        return f'Offer<{self.id}:{self.listing_id}:{self.amount}:{self.status}>'


class Favorite(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='favorites')
    vehicle = models.ForeignKey('assets.Vehicle', on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    sale_listing = models.ForeignKey(SaleListing, on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=(Q(vehicle__isnull=False) & Q(sale_listing__isnull=True))
                | (Q(vehicle__isnull=True) & Q(sale_listing__isnull=False)),
                name='favorite_exactly_one_target',
            ),
            models.UniqueConstraint(fields=['user', 'vehicle'], condition=Q(vehicle__isnull=False),
                                    name='favorite_unique_vehicle'),
            models.UniqueConstraint(fields=['user', 'sale_listing'], condition=Q(sale_listing__isnull=False),
                                    name='favorite_unique_listing'),
        ]


class SavedSearch(models.Model):
    class Kind(models.TextChoices):
        RENT = 'rent', 'Rent'
        BUY = 'buy', 'Buy'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='saved_searches')
    kind = models.CharField(max_length=4, choices=Kind.choices)
    name = models.CharField(max_length=120, blank=True)
    params = models.JSONField(default=dict, blank=True)
    alerts_enabled = models.BooleanField(default=True)
    last_alerted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def dates_passed(self) -> bool:
        """True when the saved trip dates are all in the past (no alerts then)."""
        from django.utils import timezone
        from django.utils.dateparse import parse_date

        end = parse_date(str((self.params or {}).get('end_date') or ''))
        return bool(end and end < timezone.localdate())
