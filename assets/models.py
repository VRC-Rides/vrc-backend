import datetime

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from assets.search_terms import proper_make
from vrcrides.geo import currency_for_country, era_for_year


class Vehicle(models.Model):
    class Country(models.TextChoices):
        US = 'US', 'United States'
        CA = 'CA', 'Canada'

    class Era(models.TextChoices):
        VINTAGE = 'vintage', 'Vintage'
        CLASSIC = 'classic', 'Classic'
        RETRO = 'retro', 'Retro'
        MODERN = 'modern', 'Modern'

    class DistanceUnit(models.TextChoices):
        MILES = 'mi', 'Miles'
        KM = 'km', 'Kilometres'

    class Transmission(models.TextChoices):
        MANUAL = 'manual', 'Manual'
        AUTOMATIC = 'automatic', 'Automatic'
        OTHER = 'other', 'Other'

    class Fuel(models.TextChoices):
        GASOLINE = 'gasoline', 'Gasoline'
        DIESEL = 'diesel', 'Diesel'
        ELECTRIC = 'electric', 'Electric'
        HYBRID = 'hybrid', 'Hybrid'
        OTHER = 'other', 'Other'

    class Condition(models.TextChoices):
        CONCOURS = 'concours', 'Concours'
        EXCELLENT = 'excellent', 'Excellent'
        GOOD = 'good', 'Good'
        FAIR = 'fair', 'Fair'
        PROJECT = 'project', 'Project'

    class DriveMode(models.TextChoices):
        SELF_DRIVE = 'self_drive', 'Self-drive'
        CHAUFFEUR_ONLY = 'chauffeur_only', 'Chauffeur only'

    class CancellationPolicy(models.TextChoices):
        FLEXIBLE = 'flexible', 'Flexible'
        STRICT = 'strict', 'Strict'

    name = models.CharField(max_length=120)
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='vehicles',
        null=True,
        blank=True,
    )
    # Legacy free-text category; kept in sync with `era` for old clients.
    category = models.CharField(max_length=80, blank=True)

    # Collector-car details
    year = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1886), MaxValueValidator(2100)]
    )
    make = models.CharField(max_length=80, blank=True)
    model = models.CharField(max_length=80, blank=True)
    trim = models.CharField(max_length=80, blank=True)
    era = models.CharField(max_length=10, choices=Era.choices, blank=True, db_index=True)
    description = models.TextField(blank=True)
    mileage = models.PositiveIntegerField(null=True, blank=True)
    distance_unit = models.CharField(max_length=2, choices=DistanceUnit.choices, default=DistanceUnit.MILES)
    transmission = models.CharField(max_length=10, choices=Transmission.choices, blank=True)
    fuel = models.CharField(max_length=10, choices=Fuel.choices, blank=True)
    condition = models.CharField(max_length=10, choices=Condition.choices, blank=True)
    capacity = models.PositiveIntegerField(default=1)  # seats

    # Location (exact address and pickup instructions are private)
    country = models.CharField(max_length=2, choices=Country.choices, default=Country.US, db_index=True)
    state = models.CharField(max_length=120, blank=True)  # state or province code/name
    city = models.CharField(max_length=120, blank=True, db_index=True)
    postal_code = models.CharField(max_length=12, blank=True)
    address_line = models.CharField(max_length=200, blank=True)
    pickup_instructions = models.TextField(blank=True)
    # Approximate position (city/postcode centre, 2 decimals = about 1 km) for the map and
    # distance search. Never the street address. See vrcrides/geocoding.py.
    approx_latitude = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    approx_longitude = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    location_key = models.CharField(max_length=200, blank=True)  # what the coordinates were computed from
    # Where the approximate position came from: 'postal' (ZIP or postal area), 'town' (town or city centre) or
    # 'exact' (the owner chose to show a business address). Sets the size of the area circle on the map.
    location_precision = models.CharField(max_length=8, blank=True)
    neighborhood = models.CharField(max_length=80, blank=True)
    # Off by default: the street address stays private until a booking is confirmed. An owner with a business
    # location may show it on the car page.
    show_exact_address = models.BooleanField(default=False)
    exact_latitude = models.DecimalField(max_digits=8, decimal_places=5, null=True, blank=True)
    exact_longitude = models.DecimalField(max_digits=9, decimal_places=5, null=True, blank=True)
    # Pickup and return hours (car's local time) and the gap kept free between two trips.
    pickup_hours_start = models.TimeField(default=datetime.time(9, 0))
    pickup_hours_end = models.TimeField(default=datetime.time(18, 0))
    turnaround_hours = models.PositiveSmallIntegerField(default=2, validators=[MaxValueValidator(24)])
    timezone = models.CharField(max_length=64, blank=True)
    registration_number = models.CharField(max_length=40, unique=True)

    # Rules
    min_renter_age = models.PositiveIntegerField(default=25, validators=[MinValueValidator(18), MaxValueValidator(99)])
    daily_distance_limit = models.PositiveIntegerField(null=True, blank=True)
    drive_mode = models.CharField(max_length=15, choices=DriveMode.choices, default=DriveMode.SELF_DRIVE)

    # Pricing (currency comes from the car's country, never from the user)
    currency = models.CharField(max_length=3, default='USD')
    daily_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    weekend_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    min_days = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(60)])
    security_deposit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    cancellation_policy = models.CharField(
        max_length=10, choices=CancellationPolicy.choices, default=CancellationPolicy.FLEXIBLE
    )
    instant_book = models.BooleanField(default=False)

    # Owner's intent to list for rent; public visibility also requires the listing gate.
    is_active = models.BooleanField(default=True)
    # Hidden by an admin (with the reason shown to the owner); restored by an admin.
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_reason = models.TextField(blank=True, default='')
    # Set when the owner first presses Publish. A car with no date and switched off is still a draft.
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.make = proper_make(self.make)
        self.era = era_for_year(self.year) or self.era or ''
        if self.era:
            self.category = self.era
        self.currency = currency_for_country(self.country)
        if not self.timezone:
            from vrcrides.place_zones import timezone_for_place

            self.timezone = timezone_for_place(self.country, self.state, self.city,
                                               self.approx_latitude, self.approx_longitude)
        if not self.name and (self.year or self.make or self.model):
            self.name = ' '.join(str(p) for p in (self.year, self.make, self.model) if p)
        extra_fields = {'era', 'category', 'currency', 'timezone', 'name'}
        # A car saved live (seed, admin site, import) has been published, so pausing it later is not a draft.
        if self.is_active and self.published_at is None:
            self.published_at = timezone.now()
            extra_fields.add('published_at')
        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            kwargs['update_fields'] = set(update_fields) | extra_fields
        super().save(*args, **kwargs)


def vehicle_image_upload_to(instance, filename):
    """Random name (the original may contain personal details) and a safe extension only."""
    import uuid

    from vrcrides.storage import safe_extension

    return f"vehicles/{instance.vehicle_id}/{uuid.uuid4().hex}{safe_extension(filename) or '.jpg'}"


class VehicleImage(models.Model):
    vehicle = models.ForeignKey(
        Vehicle,
        on_delete=models.CASCADE,
        related_name='images',
    )
    image = models.FileField(upload_to=vehicle_image_upload_to)
    # Smaller WebP copies, {"480": name, ...}; see vrcrides/imaging.py.
    versions = models.JSONField(default=dict, blank=True)
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self) -> str:
        return f"Image<vehicle={self.vehicle_id}>"


class Package(models.Model):
    """Optional add-on for a booking (e.g. decorated car for a wedding).

    New add-ons belong to one vehicle and use its currency. Legacy global
    packages (vehicle is null) are kept so old bookings still load, but they
    cannot be added to new bookings.
    """

    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='addons', null=True, blank=True)
    duration_minutes = models.PositiveIntegerField(default=0)
    base_price = models.DecimalField(max_digits=10, decimal_places=2)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.name
