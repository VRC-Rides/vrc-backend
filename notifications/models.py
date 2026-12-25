from django.db import models


class NotificationTask(models.Model):
    class Channel(models.TextChoices):
        EMAIL = 'email', 'Email'
        SMS = 'sms', 'SMS'
        PUSH = 'push', 'Push'

    class Status(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Failed'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='notification_tasks')
    channel = models.CharField(max_length=20, choices=Channel.choices)
    subject = models.CharField(max_length=200, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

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
