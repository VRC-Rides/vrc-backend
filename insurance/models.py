from django.db import models


class InsurancePolicy(models.Model):
    policy_number = models.CharField(max_length=100, unique=True)
    provider_name = models.CharField(max_length=120)
    coverage_amount = models.DecimalField(max_digits=12, decimal_places=2)
    active_from = models.DateField()
    active_to = models.DateField()
    is_active = models.BooleanField(default=True)

    def __str__(self) -> str:
        return self.policy_number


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
