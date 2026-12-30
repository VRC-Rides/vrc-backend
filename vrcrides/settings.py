import os
import sys
from pathlib import Path
from datetime import timedelta
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')

# --- Error tracking: Sentry ---
# Only initializes when SENTRY_DSN is set. No-op locally if you don't set one.
# Configure SENTRY_ENVIRONMENT (e.g. "production"/"staging") and SENTRY_RELEASE
# (e.g. git sha) in the deploy environment for useful release tagging.
_SENTRY_DSN = os.getenv('SENTRY_DSN', '').strip()
if _SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.django import DjangoIntegration
        from sentry_sdk.integrations.celery import CeleryIntegration

        sentry_sdk.init(
            dsn=_SENTRY_DSN,
            environment=os.getenv('SENTRY_ENVIRONMENT', 'production'),
            release=os.getenv('SENTRY_RELEASE') or None,
            integrations=[DjangoIntegration(), CeleryIntegration()],
            traces_sample_rate=float(os.getenv('SENTRY_TRACES_SAMPLE_RATE', '0.1')),
            profiles_sample_rate=float(os.getenv('SENTRY_PROFILES_SAMPLE_RATE', '0.0')),
            # Don't ship request bodies / headers by default, they often contain PII.
            # Flip explicitly via env if you need to debug a flow.
            send_default_pii=os.getenv('SENTRY_SEND_PII', 'false').strip().lower() == 'true',
        )
    except Exception:
        # Sentry must never block boot. If init fails (missing dep, bad DSN),
        # the app still serves traffic; logs will show the import error.
        pass

SECRET_KEY = os.getenv('SECRET_KEY', 'replace-this-with-a-secure-secret')
# DEBUG defaults to False, production-safe by default. Set DEBUG=True in .env for dev.
DEBUG = os.getenv('DEBUG', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}

# development | staging | production. Staging is the QA site: open to everyone, hidden from search
# engines, Stripe test keys only (vrcrides/environment.py, vrcrides/middleware.py). STAGING_ACCESS_KEY
# is optional: when set, the API asks for it in X-Staging-Key.
ENVIRONMENT = os.getenv('ENVIRONMENT', 'production' if not DEBUG else 'development').strip().lower()
STAGING_ACCESS_KEY = os.getenv('STAGING_ACCESS_KEY', '')
# QA site only (it sends no real emails): new accounts are confirmed at sign-up. Refused in production.
QA_AUTO_VERIFY_EMAIL = os.getenv('QA_AUTO_VERIFY_EMAIL', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
# QA site only: sample documents approved automatically, a "Test payment, no real money" step while there are no
# Stripe test keys, and the guest's private trip link shown on screen. Refused outside staging/development.
QA_TOOLS = os.getenv('QA_TOOLS', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
# Admin two-step login (accounts/mfa.py). Always on in production (vrcrides.environment refuses to start
# otherwise); off on the QA site. MFA_DATA_KEYS: Fernet keys that encrypt the stored secrets.
ADMIN_MFA_REQUIRED = os.getenv('ADMIN_MFA_REQUIRED', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
MFA_DATA_KEYS = os.getenv('MFA_DATA_KEYS', '').strip()
from vrcrides.environment import check_environment  # noqa: E402

check_environment(environment=ENVIRONMENT, stripe_secret_key=os.getenv('STRIPE_SECRET_KEY', ''),
                  stripe_publishable_key=os.getenv('STRIPE_PUBLISHABLE_KEY', ''),
                  debug=DEBUG, auto_verify_email=QA_AUTO_VERIFY_EMAIL, qa_tools=QA_TOOLS,
                  admin_mfa_required=ADMIN_MFA_REQUIRED, mfa_data_keys=MFA_DATA_KEYS,
                  qa_email_allow=os.getenv('QA_EMAIL_ALLOW', ''))
AUTHENTICATION_BACKENDS = ['accounts.backends.VRCAuthBackend']
ALLOWED_HOSTS = [host.strip() for host in os.getenv('ALLOWED_HOSTS', '127.0.0.1,localhost').split(',') if host.strip()]

# Fail fast in production if SECRET_KEY was not changed from the insecure default.
if not DEBUG and SECRET_KEY == 'replace-this-with-a-secure-secret':
    raise ValueError(
        'SECRET_KEY must be set to a unique value when DEBUG=False. '
        'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(50))"'
    )

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.postgres',
    'rest_framework',
    'corsheaders',
    'django_filters',
    'rest_framework_simplejwt',
    'accounts',
    'organizations',
    'users',
    'assets',
    'bookings',
    'payments',
    'insurance',
    'notifications',
    'adminops',
    'trips',
    'marketplace',
    'messaging',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'vrcrides.middleware.StagingMiddleware',
    # Rate limits per real visitor for pages the website's server renders (see the middleware).
    'vrcrides.middleware.VisitorAddressMiddleware',
    # The Django admin's log-in page has no limit of its own: 5 tries per address and account per 15 minutes.
    'vrcrides.middleware.AdminLoginLimitMiddleware',
    # WhiteNoise serves the Django admin's static assets in production without
    # a separate web server. Must come right after SecurityMiddleware.
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'vrcrides.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'vrcrides.wsgi.application'
ASGI_APPLICATION = 'vrcrides.asgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'vrcrides_db'),
        'USER': os.getenv('DB_USER', 'postgres'),
        'PASSWORD': os.getenv('DB_PASSWORD', 'postgres'),
        'HOST': os.getenv('DB_HOST', '127.0.0.1'),
        'PORT': os.getenv('DB_PORT', '5432'),
        'CONN_MAX_AGE': int(os.getenv('DB_CONN_MAX_AGE', '600')),
        'OPTIONS': {
            'connect_timeout': int(os.getenv('DB_CONNECT_TIMEOUT', '10')),
        },
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
# CompressedStaticFilesStorage (no manifest) is robust to forgotten collectstatic;
# upgrade to CompressedManifestStaticFilesStorage once your CI/deploy guarantees it runs.
# File storage: local disk for development, S3-compatible buckets when STORAGE_BACKEND=s3.
# See vrcrides/storage_config.py and DEPLOYMENT.md ("File storage").
STORAGE_BACKEND = os.getenv('STORAGE_BACKEND', 'local').strip().lower()
S3_PUBLIC_BUCKET = os.getenv('S3_PUBLIC_BUCKET', '')
S3_PRIVATE_BUCKET = os.getenv('S3_PRIVATE_BUCKET', '')
S3_REGION = os.getenv('S3_REGION', '')
S3_ENDPOINT_URL = os.getenv('S3_ENDPOINT_URL', '')
S3_ADDRESSING_STYLE = os.getenv('S3_ADDRESSING_STYLE', '')
S3_PUBLIC_CUSTOM_DOMAIN = os.getenv('S3_PUBLIC_CUSTOM_DOMAIN', '')
S3_PRIVATE_KMS_KEY_ID = os.getenv('S3_PRIVATE_KMS_KEY_ID', '')
S3_SIGNED_URL_SECONDS = int(os.getenv('S3_SIGNED_URL_SECONDS', '300'))
from vrcrides.storage_config import build_storages  # noqa: E402

STORAGES = build_storages(
    STORAGE_BACKEND=STORAGE_BACKEND, S3_PUBLIC_BUCKET=S3_PUBLIC_BUCKET, S3_PRIVATE_BUCKET=S3_PRIVATE_BUCKET,
    S3_REGION=S3_REGION, S3_ENDPOINT_URL=S3_ENDPOINT_URL, S3_PUBLIC_CUSTOM_DOMAIN=S3_PUBLIC_CUSTOM_DOMAIN,
    S3_SIGNED_URL_SECONDS=S3_SIGNED_URL_SECONDS, S3_PRIVATE_KMS_KEY_ID=S3_PRIVATE_KMS_KEY_ID,
    S3_ADDRESSING_STYLE=S3_ADDRESSING_STYLE,
)
# Delete trip/claim photos and renter insurance proofs this many days after a trip closes
# (no open claim or dispute). 0 = off (default): turn on only once the retention period is decided.
PRIVATE_FILE_RETENTION_DAYS = int(os.getenv('PRIVATE_FILE_RETENTION_DAYS', '0'))
MEDIA_URL = 'media/'
MEDIA_ROOT = Path(os.getenv('MEDIA_ROOT', str(BASE_DIR / 'media')))
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
AUTH_USER_MODEL = 'accounts.User'

# Shared only by the website's server and the API: lets the web server pass each visitor's address
# so rate limits count visitors, not the web server. Long random value (32+ characters); unset = off.
VISITOR_FORWARD_SECRET = os.getenv('VISITOR_FORWARD_SECRET', '')

_RUNNING_TESTS = len(sys.argv) > 1 and sys.argv[1] == 'test'

REST_FRAMEWORK = {
    # Rate-limit replies in plain words (vrcrides/exceptions.py).
    'EXCEPTION_HANDLER': 'vrcrides.exceptions.exception_handler',
    # How many proxies in front of the API add X-Forwarded-For (1 behind Caddy or a load balancer).
    # Unset = DRF trusts the header as sent; set it in staging/production so rate limits use the real IP.
    'NUM_PROXIES': int(os.environ['NUM_PROXIES']) if os.getenv('NUM_PROXIES', '').strip() else None,
    'DEFAULT_FILTER_BACKENDS': ['django_filters.rest_framework.DjangoFilterBackend'],
    # The browsable API (developer HTML pages) only while developing; QA and live answer JSON only.
    'DEFAULT_RENDERER_CLASSES': (
        ('rest_framework.renderers.JSONRenderer', 'rest_framework.renderers.BrowsableAPIRenderer')
        if DEBUG else ('rest_framework.renderers.JSONRenderer',)
    ),
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'vrcrides.authentication.CookieJWTAuthentication',
        'vrcrides.authentication.VersionedJWTAuthentication',
        # A guest's private trip link (Authorization: Trip <token>), only on that trip's endpoints.
        'bookings.guest_auth.TripLinkAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_THROTTLE_CLASSES': (
        'vrcrides.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ),
    'DEFAULT_THROTTLE_RATES': {
        # The test suite makes many anonymous calls from one address within a minute; tests that
        # check a limit set their own rate.
        'anon': os.getenv('THROTTLE_ANON', '100000/min' if _RUNNING_TESTS else '60/min'),
        # Per visitor, for pages the website's server renders (a page makes a couple of API calls).
        'anon_web': os.getenv('THROTTLE_ANON_WEB', '300/min'),
        'user': os.getenv('THROTTLE_USER', '600/min'),
        'auth_login': os.getenv('THROTTLE_AUTH_LOGIN', '10/min'),
        'auth_register': os.getenv('THROTTLE_AUTH_REGISTER', '5/min'),
        'auth_refresh': os.getenv('THROTTLE_AUTH_REFRESH', '60/min'),
        'auth_password': os.getenv('THROTTLE_AUTH_PASSWORD', '5/hour'),
        'auth_email': os.getenv('THROTTLE_AUTH_EMAIL', '5/hour'),
        'account_export': os.getenv('THROTTLE_ACCOUNT_EXPORT', '5/hour'),
        'account_delete': os.getenv('THROTTLE_ACCOUNT_DELETE', '10/hour'),
        'geocode': os.getenv('THROTTLE_GEOCODE', '60/min'),
        'payments_mutate': os.getenv('THROTTLE_PAYMENTS_MUTATE', '20/min'),
        'payments_read': os.getenv('THROTTLE_PAYMENTS_READ', '120/min'),
        'messages': os.getenv('THROTTLE_MESSAGES', '20/min'),
        'offers': os.getenv('THROTTLE_OFFERS', '20/hour'),
        'reports': os.getenv('THROTTLE_REPORTS', '10/hour'),
        'uploads': os.getenv('THROTTLE_UPLOADS', '60/hour'),
        'contact': os.getenv('THROTTLE_CONTACT', '5/hour'),
        'guest_booking': os.getenv('THROTTLE_GUEST_BOOKING', '6/hour'),
        'guest_booking_email': os.getenv('THROTTLE_GUEST_BOOKING_EMAIL', '3/hour'),
        'guest_link': os.getenv('THROTTLE_GUEST_LINK', '10/hour'),
    },
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=int(os.getenv('JWT_ACCESS_MINUTES', '5'))),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=int(os.getenv('JWT_REFRESH_DAYS', '7'))),
    'TOKEN_OBTAIN_SERIALIZER': 'accounts.tokens.VRCTokenObtainPairSerializer',
    'TOKEN_REFRESH_SERIALIZER': 'accounts.tokens.VRCTokenRefreshSerializer',
}

# Password reset links: single use (the token is tied to the password hash), valid 1 hour.
PASSWORD_RESET_TIMEOUT = int(os.getenv('PASSWORD_RESET_TIMEOUT', '3600'))
PASSWORD_RESET_EMAILS_PER_HOUR = int(os.getenv('PASSWORD_RESET_EMAILS_PER_HOUR', '3'))
EMAIL_VERIFY_MAX_AGE = int(os.getenv('EMAIL_VERIFY_MAX_AGE', str(3 * 24 * 3600)))

# Shared cache (rate limits must hold across gunicorn workers): Redis when CACHE_URL is set.
_cache_url = os.getenv('CACHE_URL', '').strip()
CACHES = {
    'default': (
        {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': _cache_url}
        if _cache_url else {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}
    )
}

ACCESS_COOKIE_NAME = os.getenv('ACCESS_COOKIE_NAME', 'access')
REFRESH_COOKIE_NAME = os.getenv('REFRESH_COOKIE_NAME', 'refresh')
COOKIE_SECURE = os.getenv('COOKIE_SECURE', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
COOKIE_SAMESITE = os.getenv('COOKIE_SAMESITE', 'Lax')
COOKIE_DOMAIN = os.getenv('COOKIE_DOMAIN', '')
ACCESS_COOKIE_MAX_AGE = int(
    os.getenv('ACCESS_COOKIE_MAX_AGE', str(int(SIMPLE_JWT['ACCESS_TOKEN_LIFETIME'].total_seconds())))
)
REFRESH_COOKIE_MAX_AGE = int(
    os.getenv('REFRESH_COOKIE_MAX_AGE', str(int(SIMPLE_JWT['REFRESH_TOKEN_LIFETIME'].total_seconds())))
)

CORS_ALLOW_CREDENTIALS = True
# The web app sends Idempotency-Key on payments and refunds and X-CSRFToken on writes.
from corsheaders.defaults import default_headers as _cors_default_headers  # noqa: E402

CORS_ALLOW_HEADERS = (*_cors_default_headers, 'idempotency-key', 'x-staging-key')
_cors_allowed_origins = os.getenv('CORS_ALLOWED_ORIGINS', 'http://localhost:3000')
CORS_ALLOWED_ORIGINS = [origin.strip() for origin in _cors_allowed_origins.split(',') if origin.strip()]

CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', CELERY_BROKER_URL)
CELERY_TASK_ALWAYS_EAGER = os.getenv('CELERY_TASK_ALWAYS_EAGER', 'True').strip().lower() in {'1', 'true', 'yes', 'on'}

# Celery Beat schedule (periodic tasks). Requires a `celery beat` process in prod.
def _seconds(name: str, default: str) -> float:
    return float(os.getenv(name, default))


# The SES daily sending limit when the server cannot read it from SES (sandbox: 200).
SES_DAILY_LIMIT = int(os.getenv('SES_DAILY_LIMIT', '200'))

CELERY_BEAT_SCHEDULE = {
    # Booking lifecycle: expire requests (24h) and unpaid accepted bookings (60 min),
    # start and complete trips, release payouts 24h after completion.
    'expire-bookings': {
        'task': 'bookings.tasks.expire_bookings',
        'schedule': _seconds('BOOKING_EXPIRY_SWEEP_SECONDS', '120'),
    },
    'release-due-payouts': {
        'task': 'payments.tasks.release_due_payouts',
        'schedule': _seconds('PAYOUT_SWEEP_SECONDS', '600'),
    },
    'manage-deposits': {
        'task': 'payments.tasks.manage_deposits',
        'schedule': _seconds('DEPOSIT_SWEEP_SECONDS', '900'),
    },
    'expire-offers': {
        'task': 'marketplace.tasks.expire_offers',
        'schedule': _seconds('OFFER_SWEEP_SECONDS', '900'),
    },
    'retry-failed-refunds': {
        'task': 'payments.tasks.retry_failed_refunds',
        'schedule': _seconds('REFUND_RETRY_SWEEP_SECONDS', '300'),
    },
    'recheck-settlement-holds': {
        'task': 'payments.tasks.recheck_settlement_holds',
        'schedule': _seconds('SETTLEMENT_RECHECK_SECONDS', '1800'),
    },
    'refresh-connect-accounts': {
        # Owner payout readiness is re-read from Stripe (v2 account events can be missed).
        'task': 'payments.tasks.refresh_connect_accounts',
        'schedule': _seconds('CONNECT_REFRESH_SECONDS', '3600'),
    },
    'send-waiting-emails': {
        # Emails stopped by the daily limit or a temporary error go out here, urgent first (notifications/queue.py).
        'task': 'notifications.tasks.send_waiting_emails',
        'schedule': _seconds('EMAIL_QUEUE_SWEEP_SECONDS', '120'),
    },
    'saved-search-alerts': {
        'task': 'marketplace.tasks.send_saved_search_alerts',
        'schedule': _seconds('SAVED_SEARCH_SWEEP_SECONDS', '3600'),
    },
    'trip-follow-ups': {
        # Pickup/return recorded by one side only, claims waiting for the renter's answer.
        'task': 'trips.tasks.trip_follow_ups',
        'schedule': _seconds('TRIP_FOLLOW_UP_SWEEP_SECONDS', '300'),
    },
    'send-trip-reminders': {
        'task': 'bookings.tasks.send_trip_reminders',
        'schedule': _seconds('TRIP_REMINDER_SWEEP_SECONDS', '900'),
    },
    'purge-expired-private-files': {
        # Off unless PRIVATE_FILE_RETENTION_DAYS > 0 (the task returns at once).
        'task': 'adminops.tasks.purge_expired_private_files',
        'schedule': _seconds('RETENTION_SWEEP_SECONDS', '86400'),
    },
}

# ---------------------------------------------------------------------------
# Marketplace business rules (all configurable; defaults are the v1 decisions)
# ---------------------------------------------------------------------------
def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {'1', 'true', 'yes', 'on'}


RAZORPAY_ENABLED = _flag('RAZORPAY_ENABLED', 'false')  # India is out of scope for v1
BOOKINGS_REQUIRE_INSURANCE = _flag('BOOKINGS_REQUIRE_INSURANCE', 'true')
BOOKING_REQUEST_EXPIRY_HOURS = int(os.getenv('BOOKING_REQUEST_EXPIRY_HOURS', '24'))
ADMIN_LOGIN_ATTEMPTS = os.getenv('ADMIN_LOGIN_ATTEMPTS', '5/15m')
# The card step: the dates are held only this long until the card is held (guards against fake bookings).
BOOKING_PAYMENT_WINDOW_MINUTES = int(os.getenv('BOOKING_PAYMENT_WINDOW_MINUTES', '20'))
# After the card is held: how long the owner and the license/insurance review have to approve (never past pickup).
BOOKING_APPROVAL_HOURS = int(os.getenv('BOOKING_APPROVAL_HOURS', '24'))
# A card hold is valid at the bank for about 7 days; never wait longer than this.
BOOKING_HOLD_MAX_HOURS = int(os.getenv('BOOKING_HOLD_MAX_HOURS', '144'))
# Private trip links for guests stay valid this long after the return date.
GUEST_LINK_DAYS_AFTER_TRIP = int(os.getenv('GUEST_LINK_DAYS_AFTER_TRIP', '30'))
PAYOUT_DELAY_HOURS = int(os.getenv('PAYOUT_DELAY_HOURS', '24'))
# After Stripe refuses owner account creation for a platform reason, owners see
# "temporarily unavailable" for this long, then may try again.
CONNECT_BLOCKED_RETRY_MINUTES = int(os.getenv('CONNECT_BLOCKED_RETRY_MINUTES', '60'))
DAMAGE_CLAIM_WINDOW_HOURS = int(os.getenv('DAMAGE_CLAIM_WINDOW_HOURS', '48'))
DEPOSIT_AUTH_LEAD_HOURS = int(os.getenv('DEPOSIT_AUTH_LEAD_HOURS', '24'))
# Card authorizations usually last ~7 days online; re-authorize before that.
DEPOSIT_REAUTH_AFTER_HOURS = int(os.getenv('DEPOSIT_REAUTH_AFTER_HOURS', '144'))
# Pickup and return (both sides record or confirm; the trip never starts by itself).
PICKUP_CHECK_OPEN_HOURS = float(os.getenv('PICKUP_CHECK_OPEN_HOURS', '2'))
PICKUP_REMINDER_MINUTES = int(os.getenv('PICKUP_REMINDER_MINUTES', '30'))
PICKUP_ADMIN_ALERT_MINUTES = int(os.getenv('PICKUP_ADMIN_ALERT_MINUTES', '60'))
TRIP_CAR_PHOTOS_MIN = int(os.getenv('TRIP_CAR_PHOTOS_MIN', '2'))
TRIP_ODOMETER_PHOTOS_MIN = int(os.getenv('TRIP_ODOMETER_PHOTOS_MIN', '1'))
# Readings that differ by more than this are shown to both sides to confirm.
ODOMETER_TOLERANCE = int(os.getenv('ODOMETER_TOLERANCE', '5'))
FUEL_TOLERANCE_PERCENT = int(os.getenv('FUEL_TOLERANCE_PERCENT', '13'))
# A return this long before the planned time needs a clear confirmation.
EARLY_RETURN_MINUTES = int(os.getenv('EARLY_RETURN_MINUTES', '60'))
# Damage claims: the renter answers within this time (reminder halfway); then an admin may decide without it.
CLAIM_ANSWER_HOURS = int(os.getenv('CLAIM_ANSWER_HOURS', '48'))
CLAIM_REMINDER_HOURS = int(os.getenv('CLAIM_REMINDER_HOURS', '24'))
PICKUP_HOUR_LOCAL = int(os.getenv('PICKUP_HOUR_LOCAL', '10'))
OFFER_EXPIRY_HOURS = int(os.getenv('OFFER_EXPIRY_HOURS', '72'))

# Private documents (identity, ownership, insurance, sale paperwork, trip photos).
# Stored outside MEDIA_ROOT so they are never served by the public media URL;
# only the authenticated download endpoints return them.
PRIVATE_MEDIA_ROOT = Path(os.getenv('PRIVATE_MEDIA_ROOT', str(BASE_DIR / 'private_media')))
PRIVATE_UPLOAD_MAX_BYTES = int(os.getenv('PRIVATE_UPLOAD_MAX_BYTES', str(10 * 1024 * 1024)))
# Contact-form messages are forwarded here (and kept in the admin either way).
SUPPORT_EMAIL = os.getenv('SUPPORT_EMAIL', '').strip()
ADMIN_ALERT_EMAILS = [e.strip() for e in os.getenv('ADMIN_ALERT_EMAILS', '').split(',') if e.strip()]

# --- Email ---
# Default to console backend (prints emails to stdout) so dev works with no SMTP.
# Set EMAIL_HOST in production to switch to real SMTP (SendGrid, SES, Mailgun, etc.).
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'VRC Rides <no-reply@vrcrides.com>')
_email_host = os.getenv('EMAIL_HOST', '').strip()
if _email_host:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = _email_host
    EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
    EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
    EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
    EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True').strip().lower() in {'1', 'true', 'yes', 'on'}
    EMAIL_USE_SSL = os.getenv('EMAIL_USE_SSL', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
# EMAIL_DELIVERY=ses: Amazon SES through the server's AWS role (notifications/mail.py). Outside production only
# the QA_EMAIL_ALLOW addresses get real email; everyone else goes to the test mailbox (EMAIL_HOST).
EMAIL_DELIVERY = os.getenv('EMAIL_DELIVERY', '').strip().lower()
if EMAIL_DELIVERY == 'ses':
    EMAIL_BACKEND = 'notifications.mail.RoutingEmailBackend'
SES_REGION = os.getenv('SES_REGION', 'us-west-2')
SES_CONFIGURATION_SET = os.getenv('SES_CONFIGURATION_SET', '').strip()
QA_EMAIL_ALLOW = [a.strip().lower() for a in os.getenv('QA_EMAIL_ALLOW', '').replace(',', ' ').split() if a.strip()]
EMAIL_REPLY_TO = os.getenv('EMAIL_REPLY_TO', 'vrcrides@gmail.com').strip()
# SNS topic whose bounce and complaint events the API accepts (POST /api/notifications/ses-events/).
SES_EVENTS_TOPIC_ARN = os.getenv('SES_EVENTS_TOPIC_ARN', '').strip()

# Customer/host-facing links in emails point at the web app.
FRONTEND_BASE_URL = os.getenv('FRONTEND_BASE_URL', 'http://localhost:3000')
# Public address of this API, for car photos in emails when the storage gives a relative URL.
PUBLIC_API_URL = os.getenv('PUBLIC_API_URL', '').strip()

# Map / distance search: approximate car coordinates. GEOCODING_PROVIDER=mapbox needs a key;
# without one a built-in table of city centres is used (see vrcrides/geocoding.py).
GEOCODING_PROVIDER = os.getenv('GEOCODING_PROVIDER', '').strip().lower()
GEOCODING_API_KEY = os.getenv('GEOCODING_API_KEY', '')

# Push notifications via Expo (mobile). Off unless PUSH_ENABLED; EXPO_ACCESS_TOKEN is optional
# (needed only if "enhanced push security" is turned on for the Expo project).
PUSH_ENABLED = os.getenv('PUSH_ENABLED', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
EXPO_ACCESS_TOKEN = os.getenv('EXPO_ACCESS_TOKEN', '')
TRIP_REMINDER_HOURS = int(os.getenv('TRIP_REMINDER_HOURS', '24'))

SESSION_COOKIE_SECURE = os.getenv('SESSION_COOKIE_SECURE', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
CSRF_COOKIE_SECURE = os.getenv('CSRF_COOKIE_SECURE', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# --- Production TLS / browser security (enable via env behind reverse proxy) ---
SECURE_SSL_REDIRECT = os.getenv('SECURE_SSL_REDIRECT', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}
SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '0'))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv('SECURE_HSTS_INCLUDE_SUBDOMAINS', 'False').strip().lower() in {
    '1',
    'true',
    'yes',
    'on',
}
SECURE_HSTS_PRELOAD = os.getenv('SECURE_HSTS_PRELOAD', 'False').strip().lower() in {'1', 'true', 'yes', 'on'}

# Trusted origins for CSRF when using SessionAuthentication or admin from HTTPS origins.
_csrf_trusted = os.getenv('CSRF_TRUSTED_ORIGINS', '')
CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_trusted.split(',') if o.strip()]
# The web app (a CORS-allowed origin) sends cookie-authenticated writes with an
# X-CSRFToken header, so its origin must pass Django's CSRF origin check too.
CSRF_TRUSTED_ORIGINS += [o for o in CORS_ALLOWED_ORIGINS if o not in CSRF_TRUSTED_ORIGINS]
CSRF_COOKIE_SAMESITE = COOKIE_SAMESITE
