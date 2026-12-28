"""Two-step login for admins: time-based one-time codes (RFC 6238), as BhojanGo does it
(backend/core_api/modules/identity/service/totp.py).

- Secrets: 160 random bits, base32, stored encrypted with Fernet (keys in MFA_DATA_KEYS, comma-separated: the
  first encrypts, all decrypt, so keys can be rotated).
- Codes: HMAC-SHA1, 6 digits, 30-second steps; one step of drift either way; a step is never accepted twice.
- ADMIN_MFA_REQUIRED (forced on in production by vrcrides.environment) makes every admin login need a code.
  Admins enrol with `python manage.py admin_mfa enable <email>`, which prints the otpauth link once.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from django.conf import settings

STEP_SECONDS = 30
DIGITS = 6
DRIFT_STEPS = 1
ISSUER = 'VRC Rides'


def _fernet():
    from cryptography.fernet import Fernet, MultiFernet

    keys = [k.strip() for k in (settings.MFA_DATA_KEYS or '').split(',') if k.strip()]
    if not keys:
        raise RuntimeError('MFA_DATA_KEYS is not set.')
    return MultiFernet([Fernet(k) for k in keys])


def generate_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode('ascii')


def encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode()).decode()


def _key(secret: str) -> bytes:
    s = secret.strip().replace(' ', '').upper()
    return base64.b32decode(s + '=' * (-len(s) % 8))


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def matching_step(secret: str, code: str, *, last_step: int | None = None, now: float | None = None) -> int | None:
    code = (code or '').strip().replace(' ', '')
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = current_step(now)
    found = None
    for candidate in range(step - DRIFT_STEPS, step + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, candidate), code) and found is None:
            found = candidate
    if found is None or (last_step is not None and found <= last_step):
        return None
    return found


def otpauth_uri(secret: str, account: str) -> str:
    label = quote(f'{ISSUER}:{account}')
    query = urlencode({'secret': secret, 'issuer': ISSUER, 'algorithm': 'SHA1', 'digits': DIGITS,
                       'period': STEP_SECONDS})
    return f'otpauth://totp/{label}?{query}'


def needs_mfa(user) -> bool:
    return bool(settings.ADMIN_MFA_REQUIRED) and bool(user.is_staff or user.is_superuser
                                                     or getattr(user, 'role', '') == 'admin')


def check_code(user, code: str) -> bool:
    """True and records the step when ``code`` is valid for this user's enrolled secret."""
    if not user.mfa_secret:
        return False
    step = matching_step(decrypt(user.mfa_secret), code, last_step=user.mfa_last_step)
    if step is None:
        return False
    type(user).objects.filter(pk=user.pk).update(mfa_last_step=step)
    user.mfa_last_step = step
    return True
