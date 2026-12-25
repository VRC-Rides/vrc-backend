"""Email verification gate for booking, listing, offers and messaging."""

from rest_framework import status
from rest_framework.exceptions import APIException


class EmailNotVerified(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = 'email_not_verified'

    def __init__(self):
        super().__init__()
        self.detail = {'detail': 'Verify your email address to continue.', 'code': 'email_not_verified'}


def require_verified_email(user) -> None:
    """Raise 403 code=email_not_verified unless the user may act (verified, admin, or in grace period)."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return  # authentication is enforced elsewhere
    if not user.may_act_unverified:
        raise EmailNotVerified()
