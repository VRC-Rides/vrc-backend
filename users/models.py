from django.conf import settings
from django.db import models

from vrcrides.storage import private_storage, private_upload_to


class ReviewStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'


class KYCProfile(models.Model):
    """Owner verification: government ID + proof of ownership, reviewed by an admin.

    Approving it marks the owner's organizations verified (the first listing-gate check).
    A rejected profile can be resubmitted with new documents.
    """

    Status = ReviewStatus

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='kyc_profile')
    document_type = models.CharField(max_length=50)
    document_number = models.CharField(max_length=100)
    legal_name = models.CharField(max_length=200, blank=True)
    id_document = models.FileField(storage=private_storage, upload_to=private_upload_to('kyc-id'), blank=True)
    ownership_document = models.FileField(
        storage=private_storage, upload_to=private_upload_to('kyc-ownership'), blank=True
    )
    status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    rejection_reason = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    submission_count = models.PositiveIntegerField(default=1)
    submitted_at = models.DateTimeField(auto_now_add=True)
    resubmitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f'KYC<{self.user_id}:{self.status}>'


class DriverLicense(models.Model):
    """Renter's driving licence, needed (approved) to pay for a self-drive car."""

    Status = ReviewStatus

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='driver_license')
    legal_name = models.CharField(max_length=200)
    license_number = models.CharField(max_length=40)
    issuing_country = models.CharField(max_length=2)
    issuing_region = models.CharField(max_length=4)
    expiry_date = models.DateField()
    date_of_birth = models.DateField()
    front_image = models.FileField(storage=private_storage, upload_to=private_upload_to('license'), blank=True)
    back_image = models.FileField(storage=private_storage, upload_to=private_upload_to('license'), blank=True)
    status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PENDING)
    rejection_reason = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    submission_count = models.PositiveIntegerField(default=1)
    submitted_at = models.DateTimeField(auto_now_add=True)
    resubmitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f'License<{self.user_id}:{self.status}>'

    @property
    def masked_number(self) -> str:
        n = self.license_number or ''
        return ('•' * max(0, len(n) - 4)) + n[-4:]

    def age_on(self, day) -> int:
        dob = self.date_of_birth
        return day.year - dob.year - ((day.month, day.day) < (dob.month, dob.day))
