from django.db import models


class AnalyticsSnapshot(models.Model):
    key = models.CharField(max_length=120)
    value = models.JSONField(default=dict, blank=True)
    captured_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.key


class AuditLog(models.Model):
    actor = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_logs')
    action = models.CharField(max_length=200)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'AuditLog<{self.id}:{self.action}>'


class ScheduledJobRun(models.Model):
    """Heartbeat for each Celery Beat job: when it last finished, and when admins
    were last alerted that it had stopped."""

    name = models.CharField(max_length=200, unique=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    alerted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'ScheduledJobRun<{self.name}:{self.last_run_at}>'


class ContactMessage(models.Model):
    """A message sent through the public contact form. Deleted with the sender's account."""

    class Topic(models.TextChoices):
        RENTING = 'renting', 'Renting a car'
        LISTING = 'listing', 'Listing my car'
        BUYING_SELLING = 'buying_selling', 'Buying or selling'
        ACCOUNT = 'account', 'My account'
        OTHER = 'other', 'Something else'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, null=True, blank=True, related_name='contact_messages')
    name = models.CharField(max_length=120)
    email = models.EmailField()
    topic = models.CharField(max_length=20, choices=Topic.choices, default=Topic.OTHER)
    message = models.TextField(max_length=5000)
    handled = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at',)

    def __str__(self) -> str:
        return f'ContactMessage<{self.id}:{self.topic}>'
