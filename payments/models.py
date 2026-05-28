from django.db import models


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SUCCEEDED = 'succeeded', 'Succeeded'
        SUCCESS = 'success', 'Success (Legacy)'
        FAILED = 'failed', 'Failed'
        REFUNDED = 'refunded', 'Refunded'

    class Gateway(models.TextChoices):
        STRIPE = 'stripe', 'Stripe'
        RAZORPAY = 'razorpay', 'Razorpay'

    class PayoutStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        PAID = 'paid', 'Paid'
        FAILED = 'failed', 'Failed'

    customer = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='payments', null=True, blank=True)
    organization = models.ForeignKey(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='payments',
        null=True,
        blank=True,
    )
    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD', blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    gateway = models.CharField(max_length=20, choices=Gateway.choices, null=True, blank=True)
    transaction_id = models.CharField(max_length=120, unique=True)
    idempotency_key = models.CharField(max_length=120, unique=True, null=True, blank=True)
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    host_payout_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    refunded_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    payout_status = models.CharField(max_length=20, choices=PayoutStatus.choices, default=PayoutStatus.PENDING)
    payout_reference = models.CharField(max_length=120, blank=True)
    payout_attempts = models.PositiveIntegerField(default=0)
    payout_last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'Payment<{self.transaction_id}:{self.status}>'


class OrganizationPaymentSettings(models.Model):
    organization = models.OneToOneField(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='payment_settings',
    )
    stripe_account_id = models.CharField(max_length=120, blank=True)
    # Stripe-Connect onboarding state. `stripe_charges_enabled` flips True only
    # after Stripe confirms the connected account can accept charges (driven by
    # the `account.updated` webhook). Until then, payment create is blocked.
    stripe_charges_enabled = models.BooleanField(default=False)
    stripe_payouts_enabled = models.BooleanField(default=False)
    stripe_details_submitted = models.BooleanField(default=False)
    razorpay_account_id = models.CharField(max_length=120, blank=True)
    preferred_currency = models.CharField(max_length=3, default='USD')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'OrgPaymentSettings<{self.organization_id}>'


class Deposit(models.Model):
    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='deposits')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment = models.OneToOneField('payments.Payment', on_delete=models.SET_NULL, null=True, blank=True, related_name='deposit')
    is_released = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'Deposit<{self.user_id}:{self.amount}>'


class PaymentWebhookEvent(models.Model):
    class Provider(models.TextChoices):
        STRIPE = 'stripe', 'Stripe'
        RAZORPAY = 'razorpay', 'Razorpay'

    provider = models.CharField(max_length=20, choices=Provider.choices)
    event_id = models.CharField(max_length=120)
    event_type = models.CharField(max_length=120, blank=True)
    payment = models.ForeignKey('payments.Payment', on_delete=models.SET_NULL, null=True, blank=True, related_name='webhook_events')
    payload = models.JSONField(default=dict, blank=True)
    processed = models.BooleanField(default=False)
    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('provider', 'event_id')

    def __str__(self) -> str:
        return f'Webhook<{self.provider}:{self.event_id}>'
