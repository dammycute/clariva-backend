from rest_framework import status
from rest_framework.exceptions import APIException, AuthenticationFailed, PermissionDenied
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken

from .models import User
from .sessions import is_current

# What a user with a generated password may still do: see who they are, change it, leave.
PASSWORD_CHANGE_PATHS = ('/api/auth/me/', '/api/auth/change-password/', '/api/auth/logout/')


# All a parent account may reach: itself and its own linked children. Many school endpoints
# only ask for a signed-in user, so parents are held to this list in one place.
PARENT_PATHS = ('/api/auth/', '/api/portal/', '/api/schools/by-domain/')


class PasswordChangeRequired(APIException):
    status_code = status.HTTP_403_FORBIDDEN
    default_detail = {'detail': 'Choose your own password before you continue.',
                      'code': 'password_change_required'}


REPLACED = {
    'detail': 'You were signed out because your account was opened on another device.',
    'code': 'session_replaced',
}


def _follow_the_date(user):
    """An automatic school moves to its new term on the first request of the day."""
    if not user.school_id:
        return
    from django.core.cache import cache
    from datetime import date
    key = f'session-checked:{user.school_id}:{date.today().isoformat()}'
    if cache.get(key):
        return
    from apps.schools.session import apply_auto_session
    apply_auto_session(user.school)
    cache.set(key, 1, 86400)


class SessionJWTAuthentication(JWTAuthentication):
    """The usual token check, plus: a student's token must belong to their one live session,
    and a school that has not paid is held at the billing gate.

    The user row is already loaded to check the token, so the session check adds no query.
    The billing check reads one cached row per school (apps.billing.services).
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is not None:
            if result[0].must_change_password and request.path not in PASSWORD_CHANGE_PATHS:
                raise PasswordChangeRequired()
            if result[0].role == 'parent' and not request.path.startswith(PARENT_PATHS):
                raise PermissionDenied('Parent accounts cannot open this.')
            _follow_the_date(result[0])
            from apps.billing.services import enforce     # local: keeps app loading clean
            enforce(result[0], request)
        return result

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not is_current(user, validated_token.get('sid')):
            raise AuthenticationFailed(REPLACED)
        return user


class SessionTokenRefreshSerializer(TokenRefreshSerializer):
    """A replaced device cannot keep itself alive by refreshing its token."""

    def validate(self, attrs):
        try:
            token = RefreshToken(attrs['refresh'])
        except TokenError as e:
            raise InvalidToken(e.args[0])
        user = User.objects.filter(pk=token.get('user_id')).first()
        if user is not None and not is_current(user, token.get('sid')):
            raise AuthenticationFailed(REPLACED)
        return super().validate(attrs)
