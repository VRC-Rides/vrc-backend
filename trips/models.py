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
    # True when this party confirmed the other party's record instead of taking their own photos.
    confirms_other = models.BooleanField(default=False)
    # A corrected reading keeps the original on record.
    original_odometer = models.PositiveIntegerField(null=True, blank=True)
    correction_note = models.CharField(max_length=500, blank=True)
    corrected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='+')
    corrected_at = models.DateTimeField(null=True, blank=True)
    # When this party accepted that the two readings differ.
    difference_accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['booking', 'kind', 'party'], name='one_check_per_party')]
        ordering = ['created_at']

    def __str__(self) -> str:
        return f'TripCheck<{self.booking_id}:{self.kind}:{self.party}>'


class TripPhoto(models.Model):
    class Kind(models.TextChoices):
        CAR = 'car', 'Car'
        ODOMETER = 'odometer', 'Odometer'

    check_record = models.ForeignKey(TripCheck, on_delete=models.CASCADE, related_name='photos')
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CAR)
    image = models.FileField(storage=private_storage, upload_to=private_upload_to('trip-photos'))
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def booking_id(self):
        return self.check_record.booking_id


class DamageClaim(models.Model):
    """Owner's damage claim, opened within 48h of return. Pauses payout and deposit release.

    The renter answers within CLAIM_ANSWER_HOURS; an admin decides after the answer (or once that time passed):
    approved (all asked), partly approved (some) or rejected. Only up to the deposit hold can be taken."""

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        APPROVED = 'approved', 'Approved'
        PARTLY_APPROVED = 'partly_approved', 'Approved in part'
        REJECTED = 'rejected', 'Rejected'

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='damage_claims')
    opened_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    description = models.TextField()
    amount_requested = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    answer_due_at = models.DateTimeField(null=True, blank=True)
    renter_answer = models.TextField(blank=True)
    renter_answered_at = models.DateTimeField(null=True, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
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
    class By(models.TextChoices):
        OWNER = 'owner', 'Owner'
        RENTER = 'renter', 'Renter'

    claim = models.ForeignKey(DamageClaim, on_delete=models.CASCADE, related_name='photos')
    by = models.CharField(max_length=6, choices=By.choices, default=By.OWNER)
    image = models.FileField(storage=private_storage, upload_to=private_upload_to('claim-photos'))
    created_at = models.DateTimeField(auto_now_add=True)


class TripFollowUp(models.Model):
    """One reminder or admin alert that was sent for a trip step, so the sweep sends each only once."""

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='follow_ups')
    key = models.CharField(max_length=40)  # e.g. pickup-reminder, pickup-admin, return-admin
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['booking', 'key'], name='one_follow_up_per_key')]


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
