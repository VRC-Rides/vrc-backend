from django.db import models


class AnalyticsSnapshot(models.Model):
    key = models.CharField(max_length=120)
    value = models.JSONField(default=dict, blank=True)
    captured_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.key


class AuditLog(models.Model):
    """Who did what, when, to which record, with the state before and after and the reason. Rows are only ever
    added: the site cannot change or delete them (save refuses updates, delete is refused)."""

    actor = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_logs')
    action = models.CharField(max_length=200)
    object_type = models.CharField(max_length=40, blank=True, db_index=True)
    object_id = models.CharField(max_length=40, blank=True, db_index=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def save(self, *args, **kwargs):
        if self.pk is not None and AuditLog.objects.filter(pk=self.pk).exists():
            raise PermissionError('History entries cannot be changed.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError('History entries cannot be deleted.')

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


class DocumentView(models.Model):
    """An admin opened a private document. Approving needs every document of the item opened first."""

    admin = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='+')
    kind = models.CharField(max_length=40)  # e.g. "license", "kyc"
    object_id = models.CharField(max_length=64)
    field = models.CharField(max_length=40)
    viewed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['admin', 'kind', 'object_id', 'field'],
                                               name='one_document_view_per_admin')]


class AlertState(models.Model):
    """Read and done marks for an admin alert (an AuditLog row whose action starts with "alert: "). The alert row
    itself is never changed; this row says whether an admin has seen it and whether it is dealt with."""

    alert = models.OneToOneField(AuditLog, on_delete=models.PROTECT, related_name='state')
    read_at = models.DateTimeField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    # Closed by itself (adminops.alerts.close_finished): why, and whether the item no longer exists.
    closed_note = models.CharField(max_length=200, blank=True)
    item_gone = models.BooleanField(default=False)
