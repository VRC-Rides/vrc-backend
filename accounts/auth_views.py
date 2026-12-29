from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth import get_user_model
from django.middleware.csrf import get_token
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.utils import timezone
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from organizations.models import OrganizationMember

from .models import User
from .register_serializer import RegisterSerializer
from .tokens import issue_tokens, user_for_refresh


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str | None = None) -> None:
    cookie_params = {
        "httponly": True,
        "secure": settings.COOKIE_SECURE,
        "path": "/",
    }
    if settings.COOKIE_SAMESITE:
        cookie_params["samesite"] = settings.COOKIE_SAMESITE
    if settings.COOKIE_DOMAIN:
        cookie_params["domain"] = settings.COOKIE_DOMAIN

    response.set_cookie(
        settings.ACCESS_COOKIE_NAME,
        access_token,
        max_age=settings.ACCESS_COOKIE_MAX_AGE,
        **cookie_params,
    )
    if refresh_token is not None:
        response.set_cookie(
            settings.REFRESH_COOKIE_NAME,
            refresh_token,
            max_age=settings.REFRESH_COOKIE_MAX_AGE,
            **cookie_params,
        )


def _clear_auth_cookies(response: Response) -> None:
    # Match path, domain, and samesite used when setting cookies for reliable deletion.
    # Note: Django's delete_cookie() does not accept 'secure'; matching path/domain/samesite
    # is sufficient for browsers to clear the cookie.
    delete_params: dict = {"path": "/"}
    if settings.COOKIE_DOMAIN:
        delete_params["domain"] = settings.COOKIE_DOMAIN
    if settings.COOKIE_SAMESITE:
        delete_params["samesite"] = settings.COOKIE_SAMESITE
    response.delete_cookie(settings.ACCESS_COOKIE_NAME, **delete_params)
    response.delete_cookie(settings.REFRESH_COOKIE_NAME, **delete_params)


def _user_response_payload(user):
    """The signed-in user. No customer/host role: owner access comes from organizations."""
    memberships = OrganizationMember.objects.filter(user=user).values(
        "organization_id", "organization__name", "organization__is_verified", "organization__country", "role"
    )
    return {
        "id": str(user.id),
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "phone_number": user.phone_number,
        "role": "admin" if user.is_platform_admin else "member",
        "is_admin": user.is_platform_admin,
        "is_super_admin": bool(user.is_superuser),
        "suspended": bool(getattr(user, "suspended_at", None)),
        "country": user.country,
        "is_owner": bool(memberships),
        "email_verified": user.email_verified,
        "email_verification_deadline": (
            user.email_verification_deadline.isoformat() if user.email_verification_deadline and not user.email_verified
            else None
        ),
        "organizations": [
            {
                "organization_id": m["organization_id"],
                "organization_name": m["organization__name"],
                "is_verified": m["organization__is_verified"],
                "country": m["organization__country"],
                "member_role": m["role"],
            }
            for m in memberships
        ],
    }


class AuthRegisterView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_register'

    @method_decorator(csrf_exempt)
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        user = get_user_model().objects.create_user(
            email=data["email"],
            password=data["password"],
            role=User.Role.MEMBER,
            country=data["country"],
            first_name=(data.get("first_name") or "").strip(),
            last_name=(data.get("last_name") or "").strip(),
            phone_number=(data.get("phone_number") or "").strip(),
            # The QA site sends no real emails, so its new accounts are confirmed at once (settings).
            email_verified_at=timezone.now() if settings.QA_AUTO_VERIFY_EMAIL else None,
        )
        if not settings.QA_AUTO_VERIFY_EMAIL:
            from .emails import send_verification

            send_verification(user)

        refresh = issue_tokens(user)
        response = Response(
            {"ok": True, "user": _user_response_payload(user)},
            status=status.HTTP_201_CREATED,
        )
        _set_auth_cookies(response, str(refresh.access_token), str(refresh))
        return response


class AuthLoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_login'

    @method_decorator(csrf_exempt)
    def post(self, request):
        email = request.data.get("email")
        password = request.data.get("password")
        if not email or not password:
            return Response({"detail": "Email and password are required."}, status=status.HTTP_400_BAD_REQUEST)

        user = authenticate(request, username=email, password=password)
        if user is None:
            if getattr(request, "mfa_required", False):
                return Response(_mfa_body(request), status=status.HTTP_401_UNAUTHORIZED)
            return Response({"detail": "Invalid credentials."}, status=status.HTTP_401_UNAUTHORIZED)

        refresh = issue_tokens(user)
        response = Response(
            {"ok": True, "user": _user_response_payload(user)},
            status=status.HTTP_200_OK,
        )
        _set_auth_cookies(response, str(refresh.access_token), str(refresh))
        return response


class AuthRefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_refresh'

    @method_decorator(csrf_exempt)
    def post(self, request):
        raw_refresh = request.COOKIES.get(settings.REFRESH_COOKIE_NAME)
        if not raw_refresh:
            return Response({"detail": "Refresh token cookie missing."}, status=status.HTTP_401_UNAUTHORIZED)

        try:
            user = user_for_refresh(raw_refresh)  # also refuses a session ended by a password change
        except Exception:
            response = Response({"detail": "Invalid refresh token."}, status=status.HTTP_401_UNAUTHORIZED)
            _clear_auth_cookies(response)
            return response

        new_refresh = issue_tokens(user)
        response = Response({"ok": True}, status=status.HTTP_200_OK)
        _set_auth_cookies(response, str(new_refresh.access_token), str(new_refresh))
        return response


class AuthLogoutView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @method_decorator(csrf_exempt)
    def post(self, request):
        response = Response({"ok": True}, status=status.HTTP_200_OK)
        _clear_auth_cookies(response)
        return response


@method_decorator(ensure_csrf_cookie, name="dispatch")
class AuthCsrfView(APIView):
    """CSRF token for cookie-authenticated writes. The web app keeps it in memory and
    sends it as X-CSRFToken (it cannot read the API's cookie across origins)."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({"csrfToken": get_token(request)})


class AuthMeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_user_response_payload(request.user), status=status.HTTP_200_OK)


def _mfa_body(request) -> dict:
    """Admin login needs the code from the authenticator app (accounts/mfa.py)."""
    if not getattr(request, "mfa_enrolled", False):
        return {"detail": "Two-step login is not set up for this admin account yet. Ask the site operator.",
                "mfa_required": True}
    return {"detail": "Enter the 6-digit code from your authenticator app.", "mfa_required": True}


class ThrottledTokenObtainPairView(TokenObtainPairView):
    """Mobile login (Bearer tokens): same rate limit as the web login."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "auth_login"

    def post(self, request, *args, **kwargs):
        from rest_framework.exceptions import AuthenticationFailed

        try:
            return super().post(request, *args, **kwargs)
        except AuthenticationFailed:
            if getattr(request, "mfa_required", False):
                return Response(_mfa_body(request), status=status.HTTP_401_UNAUTHORIZED)
            raise
