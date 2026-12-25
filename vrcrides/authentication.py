from django.conf import settings
from rest_framework import exceptions
from rest_framework.authentication import CSRFCheck
from rest_framework_simplejwt.authentication import JWTAuthentication


class VersionedJWTAuthentication(JWTAuthentication):
    """Bearer JWT that stops working once the user's session version moves on
    (password changed or reset, account deleted). See accounts/tokens.py."""

    def get_user(self, validated_token):
        from accounts.tokens import token_is_current

        user = super().get_user(validated_token)
        if not token_is_current(validated_token, user):
            raise exceptions.AuthenticationFailed('Session ended. Sign in again.', code='session_ended')
        return user


class CookieJWTAuthentication(VersionedJWTAuthentication):
    """
    JWT authentication that falls back to httpOnly access cookie
    when Authorization header is absent.

    A browser sends that cookie automatically, so cookie-authenticated writes must
    carry Django's CSRF token (X-CSRFToken header, from GET /api/auth/csrf/), the
    same rule DRF applies to session auth. Bearer-token clients (mobile) are not
    affected: they never use the cookie.
    """

    def authenticate(self, request):
        header = self.get_header(request)
        if header is not None:
            return super().authenticate(request)

        raw_token = request.COOKIES.get(settings.ACCESS_COOKIE_NAME)
        if not raw_token:
            return None

        validated_token = self.get_validated_token(raw_token)
        user = self.get_user(validated_token)
        self.enforce_csrf(request)
        return user, validated_token

    def enforce_csrf(self, request):
        def dummy_get_response(request):  # pragma: no cover - never called
            return None

        check = CSRFCheck(dummy_get_response)
        check.process_request(request)  # populates request.META["CSRF_COOKIE"]
        reason = check.process_view(request, None, (), {})  # None for safe methods
        if reason:
            raise exceptions.PermissionDenied(f'CSRF Failed: {reason}')
