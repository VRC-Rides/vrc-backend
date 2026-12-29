from django.db import models


class Payment(models.Model):
    """The renter's charge for one booking (rental only; the deposit is a separate hold)."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        # Card held (authorized, manual capture): not charged until the booking is approved.
        AUTHORIZED = 'authorized', 'Card held'
        SUCCEEDED = 'succeeded', 'Succeeded'
        SUCCESS = 'success', 'Success (Legacy)'
        FAILED = 'failed', 'Failed'
        REFUNDED = 'refunded', 'Refunded'
        CANCELED = 'canceled', 'Canceled'

    class Gateway(models.TextChoices):
        STRIPE = 'stripe', 'Stripe'
        RAZORPAY = 'razorpay', 'Razorpay'

    class PayoutStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        PAID = 'paid', 'Paid'
        FAILED = 'failed', 'Failed'
        NOT_DUE = 'not_due', 'Nothing to pay'

    class DisputeStatus(models.TextChoices):
        NONE = '', 'None'
        OPEN = 'open', 'Open'
        WON = 'won', 'Won'
        LOST = 'lost', 'Lost'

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
    # Card hold: authorized at checkout, captured only when the booking is approved.
    authorized_at = models.DateTimeField(null=True, blank=True)
    captured_at = models.DateTimeField(null=True, blank=True)

    # Stripe charge + settlement (a CAD charge may settle in USD on the platform balance).
    charge_id = models.CharField(max_length=120, blank=True)
    payment_method_id = models.CharField(max_length=120, blank=True)
    settlement_currency = models.CharField(max_length=3, blank=True)
    settlement_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=14, decimal_places=8, null=True, blank=True)

    # Owner payout (transfer to the connected account), due 24h after trip completion.
    payout_status = models.CharField(max_length=20, choices=PayoutStatus.choices, default=PayoutStatus.PENDING)
    payout_reference = models.CharField(max_length=120, blank=True)  # Stripe transfer id
    payout_attempts = models.PositiveIntegerField(default=0)
    payout_key_version = models.PositiveIntegerField(default=0)  # bumped after a definite Stripe error
    payout_last_error = models.TextField(blank=True)
    payout_due_at = models.DateTimeField(null=True, blank=True)
    payout_hold = models.BooleanField(default=False)
    payout_hold_reason = models.CharField(max_length=200, blank=True)
    payout_started_at = models.DateTimeField(null=True, blank=True)
    transfer_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    transfer_currency = models.CharField(max_length=3, blank=True)
    transfer_reversed_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    dispute_status = models.CharField(max_length=10, choices=DisputeStatus.choices, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['payout_status', 'payout_due_at'])]

    def __str__(self) -> str:
        return f'Payment<{self.transaction_id}:{self.status}>'


class Refund(models.Model):
    """One refund of a Payment, plus the proportional transfer reversal if the owner was paid."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'
        REPLACED = 'replaced', 'Replaced by another Stripe refund'

    class Reason(models.TextChoices):
        CANCELLATION = 'cancellation', 'Cancellation policy'
        ADMIN = 'admin', 'Admin refund'
        LATE_PAYMENT = 'late_payment', 'Payment arrived after booking ended'
        LISTING_SOLD = 'listing_sold', 'Car sold'
        STRIPE_DASHBOARD = 'stripe_dashboard', 'Refunded in the Stripe dashboard'

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name='refunds')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    reason = models.CharField(max_length=20, choices=Reason.choices)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    idempotency_key = models.CharField(max_length=120, unique=True)
    stripe_refund_id = models.CharField(max_length=120, blank=True)
    reversal_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    reversal_id = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    last_error = models.TextField(blank=True)
    # Automatic refunds that fail at Stripe are retried with the same idempotency key.
    attempts = models.PositiveIntegerField(default=0)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # Bumped after a definite Stripe error: Stripe replays a saved error for the same key, so
    # the next try looks for an existing refund/reversal first, then uses a new key.
    key_version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'Refund<{self.payment_id}:{self.amount}:{self.status}>'


class Dispute(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name='disputes')
    stripe_dispute_id = models.CharField(max_length=120, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, blank=True)
    reason = models.CharField(max_length=60, blank=True)
    status = models.CharField(max_length=40, blank=True)
    # Set when an admin reverses the owner's transfer after a lost dispute (never automatic).
    owner_reversal_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    owner_reversal_id = models.CharField(max_length=120, blank=True)
    owner_reversed_at = models.DateTimeField(null=True, blank=True)
    owner_reversed_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True,
                                          related_name='+')
    reversal_key_version = models.PositiveIntegerField(default=0)  # bumped after a definite Stripe error
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'Dispute<{self.stripe_dispute_id}:{self.status}>'


class OrganizationPaymentSettings(models.Model):
    organization = models.OneToOneField(
        'organizations.Organization',
        on_delete=models.CASCADE,
        related_name='payment_settings',
    )
    stripe_account_id = models.CharField(max_length=120, blank=True)
    stripe_account_country = models.CharField(max_length=2, blank=True)
    # Connect onboarding state of the owner's Accounts v2 account, always re-read from Stripe
    # (owner returns from onboarding, account events, hourly refresh). Owners are paid by
    # transfer (separate charges and transfers); charges happen on the platform account.
    stripe_charges_enabled = models.BooleanField(default=False)
    # configuration.recipient.capabilities.stripe_balance.payouts.status == 'active'
    stripe_payouts_enabled = models.BooleanField(default=False)
    # Stripe's requirements are known and nothing is waiting on the owner (currently or past due).
    stripe_details_submitted = models.BooleanField(default=False)
    # configuration.recipient.capabilities.stripe_balance.stripe_transfers.status == 'active'
    stripe_transfers_active = models.BooleanField(default=False)
    # requirements.summary.minimum_deadline.status ('none' when nothing is due, '' when unknown).
    stripe_requirements_status = models.CharField(max_length=20, blank=True)
    stripe_requirements_due = models.JSONField(default=list, blank=True)  # what the owner must provide
    stripe_action_needed = models.BooleanField(default=False)  # past due or rejected details
    stripe_status_checked_at = models.DateTimeField(null=True, blank=True)
    # Bumped after a definite Stripe error on account creation, so the next try uses a new key.
    stripe_account_key_version = models.PositiveIntegerField(default=0)
    # Stripe refused to create the account for a platform reason (error code), and when.
    stripe_onboarding_blocked = models.CharField(max_length=80, blank=True)
    stripe_onboarding_blocked_at = models.DateTimeField(null=True, blank=True)
    last_payout_failure = models.TextField(blank=True)
    razorpay_account_id = models.CharField(max_length=120, blank=True)
    preferred_currency = models.CharField(max_length=3, default='USD')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'OrgPaymentSettings<{self.organization_id}>'

    @property
    def payouts_ready(self) -> bool:
        return bool(self.stripe_account_id and self.stripe_payouts_enabled and self.stripe_details_submitted
                    and self.stripe_transfers_active)

    @property
    def onboarding_status(self) -> str:
        """not_started | in_progress | action_needed | ready | unavailable (Stripe refused the platform)."""
        if not self.stripe_account_id:
            if self.onboarding_blocked_now:
                return 'unavailable'
            return 'not_started'
        if self.payouts_ready:
            return 'ready'
        if self.stripe_action_needed:
            return 'action_needed'
        return 'in_progress'

    @property
    def onboarding_blocked_now(self) -> bool:
        from django.conf import settings
        from django.utils import timezone

        if not (self.stripe_onboarding_blocked and self.stripe_onboarding_blocked_at):
            return False
        wait = timezone.timedelta(minutes=settings.CONNECT_BLOCKED_RETRY_MINUTES)
        return timezone.now() - self.stripe_onboarding_blocked_at < wait


class Deposit(models.Model):
    """Security deposit: a separate card authorization (manual capture), never part of the rental charge."""

    class Status(models.TextChoices):
        SCHEDULED = 'scheduled', 'Scheduled'
        AUTHORIZED = 'authorized', 'Authorized'
        RELEASED = 'released', 'Released'
        CAPTURED = 'captured', 'Captured'
        FAILED = 'failed', 'Declined'
        CANCELED = 'canceled', 'Not needed'

    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='deposits')
    booking = models.OneToOneField(
        'bookings.Booking', on_delete=models.CASCADE, related_name='deposit', null=True, blank=True
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    payment = models.OneToOneField('payments.Payment', on_delete=models.SET_NULL, null=True, blank=True, related_name='deposit')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SCHEDULED)
    payment_intent_id = models.CharField(max_length=120, blank=True)
    authorized_at = models.DateTimeField(null=True, blank=True)
    authorize_after = models.DateTimeField(null=True, blank=True)
    release_after = models.DateTimeField(null=True, blank=True)
    captured_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    capture_approved_by = models.ForeignKey(
        'accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    is_released = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, null=True)

    def __str__(self) -> str:
        return f'Deposit<{self.user_id}:{self.amount}:{self.status}>'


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
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('provider', 'event_id')

    def __str__(self) -> str:
        return f'Webhook<{self.provider}:{self.event_id}>'


class TestPaymentIntent(models.Model):
    """QA only (payments/gateways/test_payments.py): a stand-in for a Stripe PaymentIntent while the QA
    site has no Stripe test keys. No money moves. Refused outside staging/development."""

    id = models.CharField(primary_key=True, max_length=60)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=40, default='requires_payment_method')
    capture_method = models.CharField(max_length=20, default='automatic')
    captured_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    refunded_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'TestPaymentIntent<{self.id}:{self.status}>'


class ClaimTransfer(models.Model):
    """Damage claim money taken from the deposit, sent to the owner's Stripe account once.

    Created when an admin approves a claim (in full or in part). The Stripe idempotency key is stable per
    transfer (and versioned only after a definite Stripe error, once an existing transfer was looked for), so a
    retry can never send the money twice. Failures are retried automatically and shown in the admin Money
    lists with a Retry action."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting to be sent'
        PROCESSING = 'processing', 'Sending'
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Failed'

    claim = models.OneToOneField('trips.DamageClaim', on_delete=models.CASCADE, related_name='transfer')
    booking = models.ForeignKey('bookings.Booking', on_delete=models.CASCADE, related_name='claim_transfers')
    organization = models.ForeignKey('organizations.Organization', on_delete=models.CASCADE,
                                     related_name='claim_transfers')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3)
    transfer_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    transfer_currency = models.CharField(max_length=3, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    stripe_transfer_id = models.CharField(max_length=120, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    key_version = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    next_retry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f'ClaimTransfer<{self.claim_id}:{self.amount}:{self.status}>'
