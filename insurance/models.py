from django.conf import settings
from django.db import models

from vrcrides.storage import private_storage, private_upload_to


class InsurancePolicy(models.Model):
    """An owner's policy covering a car for rentals, verified by an admin.

    VRC Rides does not sell or provide insurance; this only records the owner's
    own policy so a booking can show that coverage is in place.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending review'
        VERIFIED = 'verified', 'Verified'
        REJECTED = 'rejected', 'Rejected'

    policy_number = models.CharField(max_length=100, unique=True)
    provider_name = models.CharField(max_length=120)
    coverage_amount = models.DecimalField(max_digits=12, decimal_places=2)
    active_from = models.DateField()
    active_to = models.DateField()
    is_active = models.BooleanField(default=True)
    organization = models.ForeignKey(
        'organizations.Organization', on_delete=models.CASCADE, related_name='insurance_policies', null=True, blank=True
    )
    vehicle = models.ForeignKey(
        'assets.Vehicle', on_delete=models.CASCADE, related_name='insurance_policies', null=True, blank=True
    )
    document = models.FileField(storage=private_storage, upload_to=private_upload_to('insurance-policy'), blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    rejection_reason = models.TextField(blank=True)

    def __str__(self) -> str:
        return self.policy_number


class BookingInsurance(models.Model):
    """Per-booking insurance record: the owner's verified policy, or the renter's proof."""

    class Source(models.TextChoices):
        OWNER_POLICY = 'owner_policy', "Owner's policy"
        RENTER_PROOF = 'renter_proof', "Renter's own insurance"

    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Submitted'
        VERIFIED = 'verified', 'Verified'
        REJECTED = 'rejected', 'Rejected'

    booking = models.OneToOneField('bookings.Booking', on_delete=models.CASCADE, related_name='insurance')
    source = models.CharField(max_length=20, choices=Source.choices)
    policy = models.ForeignKey(InsurancePolicy, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    provider_name = models.CharField(max_length=120, blank=True)
    policy_number = models.CharField(max_length=100, blank=True)
    proof_document = models.FileField(storage=private_storage, upload_to=private_upload_to('insurance-proof'), blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SUBMITTED)
    rejection_reason = models.TextField(blank=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'BookingInsurance<{self.booking_id}:{self.source}:{self.status}>'


class Claim(models.Model):
    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        UNDER_REVIEW = 'under_review', 'Under Review'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'

    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='claims')
    policy = models.ForeignKey('insurance.InsurancePolicy', on_delete=models.PROTECT, related_name='claims')
    claim_amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    description = models.TextField(blank=True)
    filed_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'Claim<{self.id}:{self.status}>'
