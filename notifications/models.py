from django.db import models


class NotificationTask(models.Model):
    class Channel(models.TextChoices):
        EMAIL = 'email', 'Email'
        SMS = 'sms', 'SMS'
        PUSH = 'push', 'Push'

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Waiting to be sent'
        SENDING = 'sending', 'Sending'
        SENT = 'sent', 'Sent'
        SKIPPED = 'skipped', 'Not sent: no longer true'
        FAILED = 'failed', 'Failed for good'

    class Priority(models.IntegerChoices):
        URGENT = 0, 'Urgent (password reset, email confirmation, trip link)'
        NORMAL = 1, 'Normal'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='notification_tasks')
    channel = models.CharField(max_length=20, choices=Channel.choices)
    subject = models.CharField(max_length=200, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # The email queue (notifications/queue.py): urgent first, then oldest; a send stopped by the daily limit or a
    # temporary error waits for next_attempt_at; only a permanent error (a refused address) is FAILED.
    priority = models.PositiveSmallIntegerField(choices=Priority.choices, default=Priority.NORMAL)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=['status', 'priority', 'created_at'], name='notif_queue_idx')]

    def __str__(self) -> str:
        return f'NotificationTask<{self.id}:{self.channel}:{self.status}>'


class PushDevice(models.Model):
    """An app install that can receive push notifications (Expo push token)."""

    class Platform(models.TextChoices):
        IOS = 'ios', 'iOS'
        ANDROID = 'android', 'Android'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='push_devices')
    token = models.CharField(max_length=200, unique=True)
    platform = models.CharField(max_length=10, choices=Platform.choices)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'PushDevice<{self.user_id}:{self.platform}>'


class NotificationPreference(models.Model):
    """Which push notifications a user wants (emails are not affected)."""

    FIELDS = ('push_booking_requests', 'push_booking_updates', 'push_messages', 'push_offers', 'push_trip_reminders')

    user = models.OneToOneField('accounts.User', on_delete=models.CASCADE, related_name='notification_preference')
    push_booking_requests = models.BooleanField(default=True)
    push_booking_updates = models.BooleanField(default=True)
    push_messages = models.BooleanField(default=True)
    push_offers = models.BooleanField(default=True)
    push_trip_reminders = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def as_dict(self) -> dict:
        return {name: getattr(self, name) for name in self.FIELDS}


class EmailDelivery(models.Model):
    """One real email handed to SES, and what SES later reported for it (delivery, delay, bounce, complaint,
    reject). Sending is never reported as done until SES says "delivered" (notifications/ses_events.py)."""

    class Status(models.TextChoices):
        SENT = 'sent', 'Handed to SES'
        DELIVERED = 'delivered', 'Delivered'
        DELAYED = 'delayed', 'Delayed'
        BOUNCED = 'bounced', 'Bounced'
        COMPLAINED = 'complained', 'Marked as spam'
        REJECTED = 'rejected', 'Rejected by SES'
        FAILED = 'failed', 'Could not be handed to SES'

    message_id = models.CharField(max_length=200, blank=True, db_index=True)
    recipient = models.EmailField()
    subject = models.CharField(max_length=300, blank=True)
    notification = models.ForeignKey(NotificationTask, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='deliveries')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SENT)
    detail = models.TextField(blank=True)
    # Times from SES events: when SES accepted the message (mail.timestamp), when the receiving mail server took it
    # (delivery.timestamp), and the first delay SES reported. created_at is when we handed it to SES.
    accepted_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    first_delay_at = models.DateTimeField(null=True, blank=True)
    delay_type = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self) -> str:
        return f'EmailDelivery<{self.id}:{self.status}>'
