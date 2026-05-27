from django.db import models


class Booking(models.Model):
    class Status(models.TextChoices):
        CREATED = 'created', 'Created'
        CONFIRMED = 'confirmed', 'Confirmed'
        CANCELLED = 'cancelled', 'Cancelled'
        COMPLETED = 'completed', 'Completed'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='bookings')
    package = models.ForeignKey('assets.Package', on_delete=models.PROTECT, related_name='bookings')
    vehicle = models.ForeignKey('assets.Vehicle', on_delete=models.PROTECT, related_name='bookings')
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CREATED)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['vehicle', 'status', 'start_at']),
            models.Index(fields=['status']),
            models.Index(fields=['user']),
        ]

    def __str__(self) -> str:
        return f'Booking<{self.id}:{self.status}>'
