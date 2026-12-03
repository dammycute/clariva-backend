"""Proving who you are without a password the school hands out: codes by text or email, and links.

* Phone: staff confirm their number with a code, then may sign in with a code sent to it.
* Email: confirm an address; reset a forgotten password with a code.
* Link: an invitation or reset link lets a person choose their own password. No password is ever sent.

Every public step gives the same answer whether or not an account exists. Codes are short-lived, used once,
limited in tries, and never logged (see apps.messaging.codes)."""
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from django.core.validators import validate_email
from rest_framework.views import APIView

from apps.messaging import sms
from apps.messaging.codes import check_code, issue_code, LIFE_MINUTES
from apps.messaging.links import read_token
from apps.messaging.phone import mask_phone, normalize_phone, phone_fingerprint
from apps.messaging.send import can_receive_email, link, made_up_address, send_message
from apps.messaging.throttling import CHECK_LIMITS, SEND_LIMITS

from .access_status import end_all_sign_ins
from .models import User

# Who may use a phone to sign in and a code to reset a password. A platform admin keeps to email and password.
STAFF_ROLES = ('school_admin', 'admin_officer', 'principal', 'teacher', 'bursary')
SENT = 'If that is right, a code is on its way. It works once, for 10 minutes.'
WRONG = 'That code is wrong or has expired.'
LATER = {'wait': 'Please wait a minute before asking for another code.',
         'limit': 'Too many codes were asked for. Try again in an hour.'}


def _school(user):
    return user.school if user.school_id else None


def _today():
    return timezone.localdate().strftime('%d %b %Y')


def _sms_trouble(result):
    """A plain message when the text could not go out for a reason that is the platform's, else None."""
    if result == 'skipped_not_configured':
        return 'Text messages are not switched on yet. Ask the platform team.'
    if result == 'skipped_daily_cap':
        return 'Text messages have reached today\'s limit. Try again tomorrow.'
    return None


def _tokens(user, request):
    """The same sign-in answer the email login gives."""
    from .serializers import EmailTokenObtainPairSerializer
    from .sessions import start_session
    refresh = EmailTokenObtainPairSerializer.get_token(user)
    device_id = str(request.data.get('device_id', '') or '')
    if start_session(user, request, device_id):
        refresh = EmailTokenObtainPairSerializer.get_token(user)
    User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    return {'access': str(refresh.access_token), 'refresh': str(refresh), 'role': user.role,
            'school_id': str(user.school_id) if user.school_id else None,
            'must_change_password': user.must_change_password}


# ------------------------------------------------------------------ confirm a phone number

class PhoneSendCodeView(APIView):
    """A signed-in staff member asks for a code to confirm their number."""
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = SEND_LIMITS

    def post(self, request):
        if request.user.role not in STAFF_ROLES:
            return Response({'detail': 'This is for school staff.'}, status=status.HTTP_403_FORBIDDEN)
        number = normalize_phone(request.data.get('phone'))
        if number is None:
            return Response({'detail': 'Enter a Nigerian mobile number, such as 0803 123 4567.'}, status=status.HTTP_400_BAD_REQUEST)
        taken = User.objects.filter(phone_hash=phone_fingerprint(number), phone_verified_at__isnull=False).exclude(pk=request.user.pk).exists()
        if not taken:                                    # the same answer either way, so nobody learns whose number it is
            code, why = issue_code('verify_phone', number, request.user)
            if why:
                return Response({'detail': LATER[why]}, status=status.HTTP_429_TOO_MANY_REQUESTS)
            trouble = _sms_trouble(sms.send_code_sms(number, code, LIFE_MINUTES))
            if trouble:
                return Response({'detail': trouble}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({'detail': f'If that number is right, a code is on its way to {mask_phone(number)}. It works once, for {LIFE_MINUTES} minutes.'})


class PhoneVerifyView(APIView):
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        number = normalize_phone(request.data.get('phone'))
        if number is None or request.user.role not in STAFF_ROLES:
            return Response({'detail': WRONG}, status=status.HTTP_400_BAD_REQUEST)
        if not check_code('verify_phone', number, request.data.get('code')):
            return Response({'detail': WRONG}, status=status.HTTP_400_BAD_REQUEST)
        fingerprint = phone_fingerprint(number)
        if User.objects.filter(phone_hash=fingerprint, phone_verified_at__isnull=False).exclude(pk=request.user.pk).exists():
            return Response({'detail': 'This number cannot be used.'}, status=status.HTTP_400_BAD_REQUEST)
        User.objects.filter(pk=request.user.pk).update(phone=number, phone_hash=fingerprint, phone_verified_at=timezone.now())
        if request.user.email and can_receive_email(request.user.email):
            send_message('A4', request.user.email, {'what': 'phone number', 'changed_to': mask_phone(number), 'date': _today(),
                                                    'first_name': request.user.first_name}, school=_school(request.user))
        return Response({'verified': True, 'phone': mask_phone(number)})


# ------------------------------------------------------------------ sign in with a phone

class PhoneLoginSendView(APIView):
    """Ask for a sign-in code. The answer is the same for every number."""
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = SEND_LIMITS

    def post(self, request):
        number = normalize_phone(request.data.get('phone'))
        if number:
            user = User.objects.filter(phone_hash=phone_fingerprint(number), phone_verified_at__isnull=False,
                                       is_active=True, role__in=STAFF_ROLES).first()
            if user is not None:
                code, why = issue_code('login_phone', number, user)
                if code:
                    sms.send_code_sms(number, code, LIFE_MINUTES)
        return Response({'detail': SENT})


class PhoneLoginVerifyView(APIView):
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        number = normalize_phone(request.data.get('phone'))
        user = None
        if number:
            user = User.objects.filter(phone_hash=phone_fingerprint(number), phone_verified_at__isnull=False,
                                       is_active=True, role__in=STAFF_ROLES).first()
        ok = check_code('login_phone', number or '', request.data.get('code'))
        if not (ok and user is not None):
            return Response({'detail': 'The number or the code is wrong, or the code has expired.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_tokens(user, request))


# ------------------------------------------------------------------ forgotten password

class PasswordResetRequestView(APIView):
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = SEND_LIMITS

    def post(self, request):
        email = str(request.data.get('email') or '').strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True, role__in=STAFF_ROLES + ('super_admin',)).first() if email else None
        if user is not None and can_receive_email(email):
            code, why = issue_code('reset_password', email, user)
            if code:
                send_message('A2', email, {'code': code, 'minutes': str(LIFE_MINUTES), 'first_name': user.first_name}, school=_school(user))
        return Response({'detail': SENT})


class PasswordResetConfirmView(APIView):
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        email = str(request.data.get('email') or '').strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True, role__in=STAFF_ROLES + ('super_admin',)).first() if email else None
        password = str(request.data.get('password') or '')
        if user is not None:
            try:
                validate_password(password, user)
            except DjangoValidationError as error:
                return Response({'detail': ' '.join(error.messages), 'field': 'password'}, status=status.HTTP_400_BAD_REQUEST)
        if user is None or not check_code('reset_password', email, request.data.get('code')):
            return Response({'detail': WRONG}, status=status.HTTP_400_BAD_REQUEST)
        _save_password(user)(password)
        send_message('A3', email, {'date': _today(), 'first_name': user.first_name}, school=_school(user))
        return Response({'detail': 'Your password is saved. You can sign in now.'})


def _save_password(user):
    def apply(password):
        user.set_password(password)
        user.must_change_password = False
        user.save(update_fields=['password', 'must_change_password'])
        end_all_sign_ins(user)                       # any old sign-in stops working
    return apply


# ------------------------------------------------------------------ confirm an email

class EmailSendCodeView(APIView):
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = SEND_LIMITS

    def post(self, request):
        user = request.user
        if user.email and can_receive_email(user.email) and not user.email_verified_at:
            code, why = issue_code('confirm_email', user.email, user)
            if why:
                return Response({'detail': LATER[why]}, status=status.HTTP_429_TOO_MANY_REQUESTS)
            send_message('A1', user.email, {'code': code, 'minutes': str(LIFE_MINUTES), 'first_name': user.first_name}, school=_school(user))
        return Response({'detail': SENT})


class EmailSetView(APIView):
    """A student or parent adds, changes or removes their own email. It is optional: they sign in with the
    admission number, and a teacher can reset a password. A new address starts unconfirmed; the code flow
    below confirms it. Staff keep their email as the school gave it."""
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = SEND_LIMITS

    def post(self, request):
        user = request.user
        if user.role not in ('student', 'parent'):
            return Response({'detail': 'Ask your school admin to change this email.'}, status=status.HTTP_403_FORBIDDEN)
        email = str(request.data.get('email') or '').strip().lower()
        if email:
            try:
                validate_email(email)
            except DjangoValidationError:
                return Response({'detail': 'That does not look like an email address.'}, status=status.HTTP_400_BAD_REQUEST)
            taken = User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists()
            if made_up_address(email) or taken:
                return Response({'detail': 'That email cannot be used. Try a different one.'}, status=status.HTTP_400_BAD_REQUEST)
        if email != user.email:
            User.objects.filter(pk=user.pk).update(email=email, email_verified_at=None)
        return Response({'email': email})


class EmailVerifyView(APIView):
    permission_classes = (permissions.IsAuthenticated,)
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        user = request.user
        if not (user.email and check_code('confirm_email', user.email, request.data.get('code'))):
            return Response({'detail': WRONG}, status=status.HTTP_400_BAD_REQUEST)
        User.objects.filter(pk=user.pk).update(email_verified_at=timezone.now())
        return Response({'verified': True})


# ------------------------------------------------------------------ choose a password from a link

class SetPasswordCheckView(APIView):
    """Is this link still good? Lets the page say so before asking for a password."""
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        row = read_token(request.data.get('token'))
        if row is None:
            return Response({'valid': False, 'detail': 'This link has been used or has expired. Ask for a new one.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({'valid': True, 'first_name': row.user.first_name, 'email': row.user.email})


class SetPasswordView(APIView):
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = CHECK_LIMITS

    def post(self, request):
        row = read_token(request.data.get('token'))
        if row is None:
            return Response({'detail': 'This link has been used or has expired. Ask for a new one.'}, status=status.HTTP_400_BAD_REQUEST)
        password = str(request.data.get('password') or '')
        try:
            validate_password(password, row.user)
        except DjangoValidationError as error:
            return Response({'detail': ' '.join(error.messages), 'field': 'password'}, status=status.HTTP_400_BAD_REQUEST)
        _save_password(row.user)(password)
        row.used_at = timezone.now()
        row.save(update_fields=['used_at'])
        if row.purpose == 'reset' and row.user.email:
            send_message('A3', row.user.email, {'date': _today(), 'first_name': row.user.first_name}, school=_school(row.user))
        return Response({'detail': 'Your password is saved. You can sign in now.', 'email': row.user.email})
