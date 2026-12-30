from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeBoundary, RangeOperators
from django.db import models
from django.db.models import Func, Q


class TsTzRange(Func):
    function = 'TSTZRANGE'
    output_field = models.Field()


class Booking(models.Model):
    class Status(models.TextChoices):
        REQUESTED = 'requested', 'Requested'
        AWAITING_PAYMENT = 'awaiting_payment', 'Awaiting payment'
        # The renter's card is held (authorized, not charged); waiting for the owner and/or the
        # license and insurance review. Charged when everything is approved, released otherwise.
        HELD = 'held', 'Waiting for approval'
        CONFIRMED = 'confirmed', 'Confirmed'
        IN_PROGRESS = 'in_progress', 'In progress'
        COMPLETED = 'completed', 'Completed'
        CANCELLED = 'cancelled', 'Cancelled'
        EXPIRED = 'expired', 'Expired'
        DECLINED = 'declined', 'Declined'
        # Legacy value kept so old rows/clients still load; migrated to awaiting_payment.
        CREATED = 'created', 'Created (legacy)'

    class CancellationPolicy(models.TextChoices):
        FLEXIBLE = 'flexible', 'Flexible'
        STRICT = 'strict', 'Strict'

    class CancelledBy(models.TextChoices):
        RENTER = 'renter', 'Renter'
        OWNER = 'owner', 'Owner'
        ADMIN = 'admin', 'Admin'
        SYSTEM = 'system', 'System'

    # Statuses that hold the car's calendar (enforced by the exclusion constraint).
    HOLDING_STATUSES = ('requested', 'awaiting_payment', 'held', 'confirmed', 'in_progress')
    PAYABLE_STATUSES = ('awaiting_payment',)

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='bookings')
    package = models.ForeignKey(
        'assets.Package', on_delete=models.PROTECT, related_name='bookings', null=True, blank=True
    )
    vehicle = models.ForeignKey('assets.Vehicle', on_delete=models.PROTECT, related_name='bookings')
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.AWAITING_PAYMENT)

    # Price snapshot (copied at booking time; later edits to the car never change it).
    # total_amount = what the renter is charged for the rental (never includes the deposit).
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    days = models.PositiveIntegerField(default=1)
    daily_rate = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    weekend_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    addon_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    service_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    service_fee_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax_percent = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    deposit_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    commission_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    owner_payout_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    cancellation_policy = models.CharField(
        max_length=20, choices=CancellationPolicy.choices, default=CancellationPolicy.FLEXIBLE
    )
    instant_book = models.BooleanField(default=True)
    timezone = models.CharField(max_length=64, default='UTC')

    # Lifecycle
    expires_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    # The owner's yes: set at booking for instant-book cars, on Accept for request-to-book cars.
    owner_approved_at = models.DateTimeField(null=True, blank=True)
    held_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.CharField(max_length=10, choices=CancelledBy.choices, blank=True)
    cancellation_reason = models.TextField(blank=True)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    renter_message = models.TextField(blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)  # trip reminder (push + email)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    class Meta:
        indexes = [
            models.Index(fields=['vehicle', 'status', 'start_at'], name='bookings_vehicle_status_idx'),
            models.Index(fields=['status'], name='bookings_status_idx'),
            models.Index(fields=['user'], name='bookings_user_idx'),
            models.Index(fields=['status', 'expires_at'], name='bookings_status_expires_idx'),
        ]
        constraints = [
            ExclusionConstraint(
                name='booking_no_overlap_for_holding_statuses',
                expressions=[
                    (TsTzRange('start_at', 'end_at', RangeBoundary()), RangeOperators.OVERLAPS),
                    ('vehicle', RangeOperators.EQUAL),
                ],
                condition=Q(status__in=['requested', 'awaiting_payment', 'held', 'confirmed', 'in_progress']),
            ),
            models.CheckConstraint(condition=Q(end_at__gt=models.F('start_at')), name='booking_end_after_start'),
        ]

    def save(self, *args, **kwargs):
        # A trip always reads in the car's own zone; 'UTC' was only ever a missing value.
        if self.timezone in ('', 'UTC') and self.vehicle_id and self.vehicle.timezone:
            self.timezone = self.vehicle.timezone
            fields = kwargs.get('update_fields')
            if fields is not None:
                kwargs['update_fields'] = {*fields, 'timezone'}
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f'Booking<{self.id}:{self.status}>'

    @property
    def owner_organization(self):
        return self.vehicle.organization


class BookingEvent(models.Model):
    """Audit trail: one row per status change (written only by bookings.services.transition)."""

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='events')
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    actor = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    actor_role = models.CharField(max_length=10, blank=True)
    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    def __str__(self) -> str:
        return f'BookingEvent<{self.booking_id}:{self.from_status}->{self.to_status}>'


class GuestTripLink(models.Model):
    """A guest's private link to one trip. Only a SHA-256 of the token is stored. A link opens only
    its booking (its hidden guest account owns nothing else), expires, and can be replaced.

    `proven`: the link went to the guest's email (or, on QA only, was shown on screen because QA
    sends no email). Only a proven link may add a password or move the trip into an account."""

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='guest_links')
    token_hash = models.CharField(max_length=64, unique=True)
    proven = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=['booking', 'revoked_at'], name='guestlink_booking_idx')]

    def __str__(self) -> str:
        return f'GuestTripLink<{self.booking_id}:{"revoked" if self.revoked_at else "active"}>'


class BlockedDate(models.Model):
    """Owner-blocked calendar range for a car (inclusive dates in the car's local time zone)."""

    vehicle = models.ForeignKey('assets.Vehicle', on_delete=models.CASCADE, related_name='blocked_dates')
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['start_date']
        constraints = [
            models.CheckConstraint(condition=Q(end_date__gte=models.F('start_date')), name='blocked_end_after_start'),
        ]

    def __str__(self) -> str:
        return f'Blocked<{self.vehicle_id}:{self.start_date}..{self.end_date}>'
