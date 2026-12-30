import uuid

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models


class CustomUserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Users must have an email address")

        email = self.normalize_email(email)
        # Accounts made by admins, the demo seed or createsuperuser count as verified;
        # self sign-up (AuthRegisterView) passes email_verified_at=None explicitly.
        if "email_verified_at" not in extra_fields:
            from django.utils import timezone

            extra_fields["email_verified_at"] = timezone.now()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", "admin")

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        # One account can rent, buy and list. Only "admin" grants extra powers.
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"
        # Legacy values: kept so old rows/tokens still load; migrated to "member".
        CUSTOMER = "customer", "Customer (legacy)"
        HOST_STAFF = "host_staff", "Host Staff (legacy)"

    class Country(models.TextChoices):
        US = "US", "United States"
        CA = "CA", "Canada"
        # Legacy: India is no longer offered at signup; value kept so old rows load.
        IN = "IN", "India (legacy)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=120, blank=True)
    last_name = models.CharField(max_length=120, blank=True)
    country = models.CharField(max_length=2, choices=Country.choices, default=Country.US)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MEMBER)
    phone_number = models.CharField(max_length=20, blank=True)
    is_kyc_verified = models.BooleanField(default=False)
    stripe_customer_id = models.CharField(max_length=120, blank=True)

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)

    # Bumped on password change/reset and account deletion; tokens carry it as "sv"
    # and stop working once it moves on (signs out every other session).
    session_version = models.PositiveIntegerField(default=0)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    # Only for accounts that existed before email verification: full access until then.
    email_verification_deadline = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    # Guest checkout: one hidden account per guest booking (no password, cannot log in). It is reached
    # only through the booking's private trip link; `guest_email` is where its emails go. The
    # account's own `email` is a placeholder, so a guest never touches an existing account.
    is_guest = models.BooleanField(default=False)
    guest_email = models.EmailField(blank=True)
    # SES reported a permanent bounce or a complaint for this address: no more real email to it.
    email_suppressed = models.BooleanField(default=False)
    email_suppressed_reason = models.CharField(max_length=20, blank=True, default='')  # 'bounce' or 'complaint'
    email_suppressed_at = models.DateTimeField(null=True, blank=True)
    # Made by `seed_qa_accounts` for the QA site; refused at login anywhere else (accounts/backends.py).
    is_qa_account = models.BooleanField(default=False)
    # Admin two-step login (accounts/mfa.py): Fernet-encrypted TOTP secret and the last accepted step.
    mfa_secret = models.TextField(blank=True, default='')
    mfa_last_step = models.BigIntegerField(null=True, blank=True)
    # Suspended by an admin (adminops/console.py): may log in to see existing trips, their messages and support;
    # cannot book, list, sell, offer or start new chats. Cars and sale listings are hidden until restored.
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspended_reason = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)

    objects = CustomUserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []


    def save(self, *args, **kwargs):
        # A bounced or complaining address stays suppressed until the person changes it (notifications/ses_events.py).
        if self.pk and self.email_suppressed:
            old = type(self).objects.filter(pk=self.pk).values_list('email', 'guest_email').first()
            if old and (old[0] != self.email or old[1] != self.guest_email):
                self.email_suppressed = False
                self.email_suppressed_reason = ''
                self.email_suppressed_at = None
                fields = kwargs.get('update_fields')
                if fields is not None:
                    kwargs['update_fields'] = {*fields, 'email_suppressed', 'email_suppressed_reason',
                                               'email_suppressed_at'}
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email

    @property
    def contact_email(self) -> str:
        """Where this account's emails go (a guest's real address, else the login email)."""
        return self.guest_email if self.is_guest else self.email

    @property
    def is_platform_admin(self) -> bool:
        return bool(self.is_superuser or self.role == self.Role.ADMIN)

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def may_act_unverified(self) -> bool:
        """Verified, an admin, or an existing account still inside its grace period."""
        from django.utils import timezone

        if self.email_verified or self.is_platform_admin:
            return True
        if self.is_guest:  # reached only through one trip's private link, limited to that trip
            return True
        return bool(self.email_verification_deadline and timezone.now() < self.email_verification_deadline)

    @property
    def display_name(self) -> str:
        full = f"{self.first_name} {self.last_name[:1]}".strip()
        return full or "VRC member"
