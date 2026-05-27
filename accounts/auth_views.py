from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth import get_user_model
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from organizations.models import Organization, OrganizationMember

from .models import User
from .register_serializer import RegisterSerializer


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
    memberships = OrganizationMember.objects.filter(user=user).values(
        "organization_id", "organization__name", "role"
    )
    return {
        "id": str(user.id),
        "email": user.email,
        "role": user.role,
        "country": user.country,
        "organizations": [
            {
                "organization_id": m["organization_id"],
                "organization_name": m["organization__name"],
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
            role=data["role"],
            country=data["country"],
            first_name=(data.get("first_name") or "").strip(),
            last_name=(data.get("last_name") or "").strip(),
        )

        organization_name = (data.get("organization_name") or "").strip()
        if data["role"] == User.Role.HOST_STAFF and organization_name:
            org = Organization.objects.create(name=organization_name, owner=user, is_verified=False)
            OrganizationMember.objects.create(
                user=user, organization=org, role=OrganizationMember.Role.OWNER
            )

        refresh = RefreshToken.for_user(user)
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
            return Response({"detail": "Invalid credentials."}, status=status.HTTP_401_UNAUTHORIZED)

        refresh = RefreshToken.for_user(user)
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
            refresh = RefreshToken(raw_refresh)
            user_id = refresh.get("user_id")
            user = get_user_model().objects.get(id=user_id, is_active=True)
        except Exception:
            return Response({"detail": "Invalid refresh token."}, status=status.HTTP_401_UNAUTHORIZED)

        new_refresh = RefreshToken.for_user(user)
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


class AuthMeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        memberships = OrganizationMember.objects.filter(user=user).values(
            "organization_id", "organization__name", "role"
        )
        payload = {
            "id": str(user.id),
            "email": user.email,
            "role": user.role,
            "country": user.country,
            "organizations": [
                {
                    "organization_id": m["organization_id"],
                    "organization_name": m["organization__name"],
                    "member_role": m["role"],
                }
                for m in memberships
            ],
        }
        return Response(payload, status=status.HTTP_200_OK)
