"""JWT tokens that carry the user's session version ("sv").

Changing or resetting the password (or deleting the account) bumps
`User.session_version`; every token minted before that stops working, on the
web (cookies) and on mobile (Bearer + /api/token/refresh/). Tokens minted
before this release have no "sv" claim and count as version 0.
"""

from django.contrib.auth import get_user_model
from rest_framework_simplejwt.exceptions import AuthenticationFailed, InvalidToken
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import RefreshToken

SESSION_CLAIM = 'sv'


def issue_tokens(user) -> RefreshToken:
    """A refresh token (and, via .access_token, an access token) for the user's current session version."""
    refresh = RefreshToken.for_user(user)
    refresh[SESSION_CLAIM] = user.session_version
    return refresh


def token_is_current(token, user) -> bool:
    return int(token.get(SESSION_CLAIM, 0) or 0) == int(user.session_version or 0)


def user_for_refresh(raw_refresh: str):
    """The active user a refresh token belongs to, only if the token's session is still current."""
    refresh = RefreshToken(raw_refresh)
    user_id = refresh.get(api_settings.USER_ID_CLAIM)
    user = get_user_model().objects.get(**{api_settings.USER_ID_FIELD: user_id}, is_active=True)
    if not token_is_current(refresh, user):
        raise InvalidToken('Session ended.')
    return user


class VRCTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token[SESSION_CLAIM] = user.session_version
        return token


class VRCTokenRefreshSerializer(TokenRefreshSerializer):
    """Mobile refresh: refuses tokens from an ended session or a deactivated account."""

    def validate(self, attrs):
        try:
            user = user_for_refresh(attrs['refresh'])
        except get_user_model().DoesNotExist as exc:
            raise AuthenticationFailed('Session ended.', code='session_ended') from exc
        except InvalidToken as exc:
            raise AuthenticationFailed('Session ended.', code='session_ended') from exc
        new = issue_tokens(user)
        return {'access': str(new.access_token), 'refresh': str(new)}
