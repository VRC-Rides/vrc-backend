"""Forgot / reset / change password and email verification."""

import hashlib
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from . import emails
from .tasks import send_password_reset_for
from .tokens import issue_tokens

logger = logging.getLogger(__name__)

FORGOT_ANSWER = 'If an account exists for that email, we sent a link to reset the password. Check your inbox.'
INVALID_LINK = {'detail': 'This link is invalid or has expired. Ask for a new one.', 'code': 'invalid_link'}


def _new_password_errors(password, user=None):
    try:
        validate_password(password, user=user)
    except DjangoValidationError as exc:
        return list(exc.messages)
    return None


def end_other_sessions(user) -> None:
    """Every token minted before now stops working (web cookies and mobile tokens)."""
    type(user).objects.filter(pk=user.pk).update(session_version=F('session_version') + 1)
    user.refresh_from_db(fields=['session_version'])


def email_quota_ok(email: str) -> bool:
    """At most N reset emails per address per hour, whatever IP asks (silent: same answer)."""
    key = 'pwreset:' + hashlib.sha256(email.encode()).hexdigest()
    cache.add(key, 0, timeout=3600)
    try:
        sent = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=3600)
        sent = 1
    return sent <= settings.PASSWORD_RESET_EMAILS_PER_HOUR


class _EmailSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


@method_decorator(csrf_exempt, name='dispatch')
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_password'

    def post(self, request):
        data = _EmailSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        email = data.validated_data['email'].strip().lower()
        try:
            send_password_reset_for.delay(email)
        except Exception:  # noqa: BLE001 - broker down: same answer, the user can ask again
            logger.exception('Could not queue a password reset')
        return Response({'detail': FORGOT_ANSWER})


@method_decorator(csrf_exempt, name='dispatch')
class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_password'

    def post(self, request):
        uid = str(request.data.get('uid') or '')
        token = str(request.data.get('token') or '')
        password = str(request.data.get('new_password') or '')
        User = get_user_model()
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)), is_active=True, deleted_at__isnull=True)
        except (User.DoesNotExist, ValueError, TypeError, OverflowError, DjangoValidationError):
            user = None
        if user is None or not default_token_generator.check_token(user, token):
            return Response(INVALID_LINK, status=status.HTTP_400_BAD_REQUEST)
        errors = _new_password_errors(password, user)
        if errors:
            return Response({'new_password': errors}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            user.set_password(password)
            user.save(update_fields=['password'])
            end_other_sessions(user)
            # Opening the emailed link proves the address.
            if user.email_verified_at is None:
                type(user).objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
        emails.send_password_changed(user)
        return Response({'detail': 'Your password was changed. Log in with the new password.'})


class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_password'

    def post(self, request):
        user = request.user
        current = str(request.data.get('current_password') or '')
        password = str(request.data.get('new_password') or '')
        if not user.check_password(current):
            return Response({'current_password': ['Your current password is not correct.']},
                            status=status.HTTP_400_BAD_REQUEST)
        errors = _new_password_errors(password, user)
        if errors:
            return Response({'new_password': errors}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            user.set_password(password)
            user.save(update_fields=['password'])
            end_other_sessions(user)
        emails.send_password_changed(user)
        refresh = issue_tokens(user)
        body = {'detail': 'Password changed. Other devices were signed out.'}
        if request.META.get('HTTP_AUTHORIZATION'):  # mobile: tokens in the body (web never sees them)
            body.update(access=str(refresh.access_token), refresh=str(refresh))
            return Response(body)
        from .auth_views import _set_auth_cookies

        response = Response(body)
        _set_auth_cookies(response, str(refresh.access_token), str(refresh))
        return response


@method_decorator(csrf_exempt, name='dispatch')
class VerifyEmailView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_email'

    def post(self, request):
        payload = emails.read_verification_token(str(request.data.get('token') or ''))
        User = get_user_model()
        user = None
        if payload:
            user = User.objects.filter(pk=payload.get('u'), is_active=True, deleted_at__isnull=True).first()
        # The link proves only the address it was sent to: an email change makes old links useless.
        if user is None or user.email.lower() != payload.get('e'):
            return Response(INVALID_LINK, status=status.HTTP_400_BAD_REQUEST)
        if user.email_verified_at is None:
            User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
            from notifications.services import notify

            notify(user=user, event='welcome')
        return Response({'detail': 'Your email address is confirmed.', 'email_verified': True})


class ResendVerificationView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth_email'

    def post(self, request):
        if request.user.email_verified:
            return Response({'detail': 'Your email address is already confirmed.', 'already_verified': True})
        emails.send_verification(request.user)
        return Response({'detail': f'We sent a new confirmation link to {request.user.email}.'})
