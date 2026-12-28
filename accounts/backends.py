"""Password login with two extra rules, used by every login path (web cookies, mobile tokens, Django admin).

1. QA accounts (User.is_qa_account, made by `seed_qa_accounts` on the QA site) log in only on the QA site or in
   development, never on the live site.
2. When ADMIN_MFA_REQUIRED is on, admins also need a valid 6-digit code (field `otp`). Without one the login
   fails and `request.mfa_required` is set, so the login views can ask for the code.
"""

from django.conf import settings
from django.contrib.auth.backends import ModelBackend

from . import mfa


def _otp_from(request) -> str:
    if request is None:
        return ''
    data = getattr(request, 'data', None)
    if data is not None and hasattr(data, 'get'):
        value = data.get('otp')
        if value:
            return str(value)
    return str(getattr(request, 'POST', {}).get('otp', '') or '')


def qa_accounts_allowed() -> bool:
    return (settings.ENVIRONMENT or '').lower() in ('staging', 'development')


class VRCAuthBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is None:
            return None
        if getattr(user, 'is_qa_account', False) and not qa_accounts_allowed():
            return None
        if mfa.needs_mfa(user):
            if not mfa.check_code(user, _otp_from(request)):
                if request is not None:
                    request.mfa_required = True
                    request.mfa_enrolled = bool(user.mfa_secret)
                return None
        return user
