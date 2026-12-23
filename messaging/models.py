"""Messaging between the two sides of a booking or of a sale listing, plus blocks and reports."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Conversation(models.Model):
    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, null=True, blank=True,
                                related_name='conversations')
    sale_listing = models.ForeignKey('marketplace.SaleListing', on_delete=models.CASCADE, null=True, blank=True,
                                     related_name='conversations')
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
                              related_name='+')  # interested buyer, for listing conversations
    participants = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='conversations')
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-last_message_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['booking'], condition=Q(booking__isnull=False),
                                    name='one_conversation_per_booking'),
            models.UniqueConstraint(fields=['sale_listing', 'buyer'], condition=Q(sale_listing__isnull=False),
                                    name='one_conversation_per_listing_buyer'),
            models.CheckConstraint(
                condition=(Q(booking__isnull=False) & Q(sale_listing__isnull=True))
                | (Q(booking__isnull=True) & Q(sale_listing__isnull=False) & Q(buyer__isnull=False)),
                name='conversation_has_one_subject',
            ),
        ]


class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    body = models.TextField(max_length=4000)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [models.Index(fields=['conversation', 'created_at'], name='message_conv_created_idx')]


class UserBlock(models.Model):
    blocker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='blocks_made')
    blocked = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['blocker', 'blocked'], name='unique_user_block')]


class Report(models.Model):
    class Kind(models.TextChoices):
        USER = 'user', 'Member'
        MESSAGE = 'message', 'Message'
        CONVERSATION = 'conversation', 'Conversation'
        VEHICLE = 'vehicle', 'Rental listing'
        SALE_LISTING = 'sale_listing', 'Sale listing'
        REVIEW = 'review', 'Review'

    class Reason(models.TextChoices):
        SPAM = 'spam', 'Spam or scam'
        ABUSE = 'abuse', 'Harassment or abuse'
        FRAUD = 'fraud', 'Fraud or misleading listing'
        OFF_PLATFORM = 'off_platform', 'Asked to pay outside the platform'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        RESOLVED = 'resolved', 'Resolved'
        DISMISSED = 'dismissed', 'Dismissed'

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reports_made')
    kind = models.CharField(max_length=14, choices=Kind.choices)
    object_id = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=14, choices=Reason.choices)
    details = models.TextField(blank=True, max_length=2000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    resolution_note = models.TextField(blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'created_at'], name='report_status_created_idx')]
