import logging
import secrets
import string


from apps.background import after_response
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken
from django.conf import settings
from django.contrib.auth.hashers import check_password
from .serializers import (
    AdminCreateUserSerializer, ChangePasswordSerializer, GenerateAdminLoginSerializer,
    OnboardSerializer, SelfUpdateSerializer, UserSerializer,
)
from .models import User
from .sessions import start_session, end_session
from .throttling import SignInThrottle, SignUpThrottle
from apps.messaging import events
from apps.messaging.codes import LIFE_MINUTES, issue_code
from apps.messaging.links import create_set_password_token, set_password_link
from apps.messaging.send import send_message

logger = logging.getLogger('apps')

# Every way into an account shares the same limits (the order is in throttling.py).
SIGN_IN_LIMITS = (SignInThrottle,)
# Signing a school up is not something a computer lab does together.
SIGN_UP_LIMITS = (SignUpThrottle,)


class IsSuperAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return (
            request.user
            and request.user.is_authenticated
            and request.user.role == 'super_admin'
        )


class IsAdminRole(permissions.BasePermission):
    """Only super_admin and school_admin can create users."""
    def has_permission(self, request, view):
        return (
            request.user
            and request.user.is_authenticated
            and request.user.role in ('super_admin', 'school_admin')
        )


INVALID_STUDENT_LOGIN = 'Invalid student ID or password'


class OnboardView(generics.CreateAPIView):
    """Public endpoint for new school registration. Only creates school_admin accounts."""
    serializer_class = OnboardSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = SIGN_UP_LIMITS

    @staticmethod
    def _announce(user, code):
        """The welcome, the owner's alerts and the email-confirmation code. Each one may fail on its own."""
        try:
            from apps.billing.term_dates import alert_new_school
            alert_new_school(user.school)
        except Exception:                      # the school is created; a failed alert must not undo that
            logger.exception('Could not send the new-school term date alert')
        events.safely(events.welcome, user.school, user)                                   # B1
        events.safely(events.school_event, user.school, 'New school', 'registered on Clarriva')   # P3
        if code:
            events.safely(send_message, 'A1', user.email, {'code': code, 'minutes': str(LIFE_MINUTES),
                                                          'first_name': user.first_name}, school=user.school)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        code, _ = issue_code('confirm_email', user.email, user)                              # A1: confirm the email
        after_response(self._announce, user, code)         # the emails go out after the answer, not before it
        refresh = RefreshToken.for_user(user)
        refresh['role'] = user.role
        refresh.access_token['role'] = user.role
        return Response({
            'user': UserSerializer(user).data,
            'access': str(refresh.access_token),
            'refresh': str(refresh),
        }, status=201)


class AdminCreateUserView(generics.CreateAPIView):
    """Admin-only endpoint for creating users with role assignment."""
    serializer_class = AdminCreateUserSerializer
    permission_classes = (permissions.IsAuthenticated, IsAdminRole)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(user).data, status=201)


PASSWORD_SYMBOLS = '!@#$%&*?'


def generate_password(length=16):
    """A random password that passes the validators: mixed case, a digit and a symbol."""
    alphabet = string.ascii_letters + string.digits + PASSWORD_SYMBOLS
    chars = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice(PASSWORD_SYMBOLS),
    ]
    chars += [secrets.choice(alphabet) for _ in range(max(0, length - len(chars)))]
    secrets.SystemRandom().shuffle(chars)
    return ''.join(chars)


class ChangePasswordView(generics.GenericAPIView):
    """Change your own password. Also clears the must-change flag from a generated one."""
    serializer_class = ChangePasswordSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        events.safely(events.password_changed, request.user)                                 # A3
        return Response({'detail': 'Password changed. Use the new one next time you sign in.'})


def platform_sign_in():
    """Where a platform admin signs in: the bare domain, not a school subdomain."""
    domain = (getattr(settings, 'PLATFORM_DOMAIN', '') or 'clarriva.com').strip()
    scheme = 'http' if domain == 'localhost' or domain.endswith('.localhost') else 'https'
    return f'{scheme}://{domain}/login'


class AdminGenerateLoginView(generics.GenericAPIView):
    """Super admin invites another admin from an email.

    The invitation is a single-use link to choose a password (never a password). If the email
    could not be sent, the link comes back once so it can be handed over."""
    serializer_class = GenerateAdminLoginSerializer
    permission_classes = (permissions.IsAuthenticated, IsSuperAdmin)

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        email = data['email']

        base = email.split('@')[0][:30] or 'admin'
        username = base
        counter = 1
        while User.objects.filter(username__iexact=username).exists():
            username = f'{base}{counter}'
            counter += 1

        user = User(
            username=username,
            email=email,
            first_name=data.get('first_name', ''),
            last_name=data.get('last_name', ''),
            role='super_admin',
            is_staff=True,
            must_change_password=True,
        )
        user.set_unusable_password()                       # nobody knows a password: they choose their own
        user.save()
        token = create_set_password_token(user, 'invite')
        emailed = events.safely(events.platform_admin_invited, user, request.user, token)   # A10
        body = {'user': UserSerializer(user).data, 'email': user.email, 'emailed': emailed}
        if not emailed:
            # The email could not go out: show the single-use link once, so it can be handed over. Never a password.
            body['link'] = set_password_link(user, token)
        return Response(body, status=status.HTTP_201_CREATED)

class MeView(generics.RetrieveUpdateAPIView):
    def get_serializer_class(self):
        if self.request.method in permissions.SAFE_METHODS:
            return UserSerializer
        return SelfUpdateSerializer

    def get_object(self):
        return self.request.user

    def _data(self, user):
        from apps.schools.centres import is_centre
        # The web picks the centre menus and wording from this.
        return {**UserSerializer(user).data, 'is_centre': is_centre(user.school)}

    def retrieve(self, request, *args, **kwargs):
        return Response(self._data(request.user))

    def update(self, request, *args, **kwargs):
        super().update(request, *args, **kwargs)
        return Response(self._data(request.user))

class StudentLoginView(generics.GenericAPIView):
    permission_classes = (permissions.AllowAny,)
    # A browser may still hold an old token (a lab computer, a hub that was set up again). Signing in never
    # needs it, and checking it would refuse the student with "User not found".
    authentication_classes = ()
    throttle_classes = SIGN_IN_LIMITS

    def post(self, request):
        student_id = request.data.get('student_id', '').strip()
        password = request.data.get('password', '')
        school_id = request.data.get('school_id')
        school_code = str(request.data.get('school') or '').strip().lower()

        if not student_id:
            return Response({'detail': 'Student ID is required'}, status=status.HTTP_400_BAD_REQUEST)
        if not password:
            return Response({'detail': 'Password is required'}, status=status.HTTP_400_BAD_REQUEST)
        hub_exam = None
        if getattr(settings, 'HUB_MODE', False):
            # On the school's exam hub a student signs in with the admission number and their password, or the
            # backup PIN from a slip. The sign-in opens one exam only.
            from apps.hub.local import hub_sign_in
            found = hub_sign_in(student_id, password)
            if found is None:
                return Response({'detail': 'Wrong admission number or password.'}, status=status.HTTP_400_BAD_REQUEST)
            user, hub_exam = found
        else:
            # A school keeps its own admission numbers, so two schools can share one. The school (its
            # address name) is optional while the number is only used once; a shared number needs it.
            # The generated login email or username also works.
            students = User.objects.filter(role='student')
            if school_id:
                students = students.filter(school_id=school_id)
            if school_code:
                students = students.filter(school__subdomain__iexact=school_code)
            by_number = list(students.filter(
                student_profile__admission_no__in=[student_id, student_id.upper()])[:2])
            user = (by_number[0] if len(by_number) == 1 else None
                    or students.filter(email__iexact=student_id).first()
                    or students.filter(username__iexact=student_id).first())
            if user is None:
                return Response({'detail': INVALID_STUDENT_LOGIN}, status=status.HTTP_400_BAD_REQUEST)

            if not user.is_active or not check_password(password, user.password):
                return Response({'detail': INVALID_STUDENT_LOGIN}, status=status.HTTP_400_BAD_REQUEST)

        sid = start_session(user, request, request.data.get('device_id', ''))
        refresh = RefreshToken.for_user(user)
        refresh['role'] = 'student'
        refresh['school_id'] = str(user.school_id) if user.school_id else None
        if sid:
            refresh['sid'] = sid
        if hub_exam:
            refresh['hub_exam'] = hub_exam
        access = refresh.access_token
        access['role'] = 'student'
        access['school_id'] = str(user.school_id) if user.school_id else None
        return Response({
            'access': str(access),
            'refresh': str(refresh),
            'role': 'student',
            'student_name': user.get_full_name(),
            'school_id': str(user.school_id) if user.school_id else None,
        })


class LogoutView(generics.GenericAPIView):
    """Blacklist the supplied refresh token."""
    permission_classes = (permissions.IsAuthenticated,)

    def post(self, request):
        from rest_framework_simplejwt.exceptions import TokenError
        try:
            RefreshToken(request.data.get('refresh', '')).blacklist()
        except TokenError:
            pass
        end_session(request.user)          # the student's other tokens stop working too
        return Response(status=status.HTTP_204_NO_CONTENT)


class UserListView(generics.ListAPIView):
    serializer_class = UserSerializer
    permission_classes = (permissions.IsAuthenticated, IsSuperAdmin)

    def get_queryset(self):
        return User.objects.select_related('student_profile', 'student_profile__class_group').all()
