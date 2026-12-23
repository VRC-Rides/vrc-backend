from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from vrcrides.storage import private_storage, private_upload_to


class TripCheck(models.Model):
    """Check-in (pickup) or check-out (return) record by one party."""

    class Kind(models.TextChoices):
        CHECK_IN = 'check_in', 'Check-in'
        CHECK_OUT = 'check_out', 'Check-out'

    class Party(models.TextChoices):
        RENTER = 'renter', 'Renter'
        OWNER = 'owner', 'Owner'

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='checks')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    party = models.CharField(max_length=10, choices=Party.choices)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    odometer = models.PositiveIntegerField()
    fuel_level = models.PositiveSmallIntegerField(validators=[MaxValueValidator(100)])  # percent
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['booking', 'kind', 'party'], name='one_check_per_party')]
        ordering = ['created_at']

    def __str__(self) -> str:
        return f'TripCheck<{self.booking_id}:{self.kind}:{self.party}>'


class TripPhoto(models.Model):
    check_record = models.ForeignKey(TripCheck, on_delete=models.CASCADE, related_name='photos')
    image = models.FileField(storage=private_storage, upload_to=private_upload_to('trip-photos'))
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def booking_id(self):
        return self.check_record.booking_id


class DamageClaim(models.Model):
    """Owner's damage claim, opened within 48h of return. Pauses payout and deposit release."""

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='damage_claims')
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    description = models.TextField()
    amount_requested = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    capture_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    decision_note = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'DamageClaim<{self.booking_id}:{self.status}>'


class DamageClaimPhoto(models.Model):
    claim = models.ForeignKey(DamageClaim, on_delete=models.CASCADE, related_name='photos')
    image = models.FileField(storage=private_storage, upload_to=private_upload_to('claim-photos'))
    created_at = models.DateTimeField(auto_now_add=True)


class Review(models.Model):
    """One review per party per completed booking."""

    class Direction(models.TextChoices):
        RENTER_TO_OWNER = 'renter_to_owner', 'Renter reviewing owner'
        OWNER_TO_RENTER = 'owner_to_renter', 'Owner reviewing renter'

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='reviews')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews_written')
    subject = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews_received')
    direction = models.CharField(max_length=20, choices=Direction.choices)
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(blank=True, max_length=2000)
    is_hidden = models.BooleanField(default=False)  # admins can hide reported reviews
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['booking', 'direction'], name='one_review_per_side')]
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'Review<{self.booking_id}:{self.direction}:{self.rating}>'
