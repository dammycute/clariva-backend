import re

from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from apps.guardian.models import GuardianStudent
from apps.guardian.services import generated_parent
from .models import User
from .sessions import start_session


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop('username', None)
        self.fields['email'] = serializers.CharField()

    def validate(self, attrs):
        # A school's own address sends its subdomain, so an account from another
        # school cannot sign in at the wrong door.
        school = ''
        if isinstance(getattr(self, 'initial_data', None), dict):
            school = str(self.initial_data.get('school') or '').strip().lower()
        login = attrs.pop('email').strip()
        if '@' not in login:
            # a parent signs in with their child's admission number
            # The same number can belong to two schools; the school (when sent) tells them apart.
            filters = {'student__student_profile__admission_no__in': [login, login.upper()]}
            if school:
                filters['student__school__subdomain__iexact'] = school
            parents = {p.pk: p for p in (generated_parent(student__pk=pk) for pk in
                       GuardianStudent.objects.filter(guardian__role='parent', **filters)
                       .values_list('student_id', flat=True)[:3]) if p}
            if len(parents) == 1:
                login = next(iter(parents.values())).username
        attrs['username'] = login
        data = super().validate(attrs)
        user = self.user
        if school and user.role != 'super_admin':
            own = (user.school.subdomain or '').lower() if user.school_id else ''
            if own != school:
                raise AuthenticationFailed(
                    'This account does not belong to this school. Sign in at your own school address.'
                )
        request = self.context.get('request')
        device_id = request.data.get('device_id', '') if request is not None else ''
        if start_session(user, request, device_id):
            # the tokens were made before the session existed; make them again so they carry it
            refresh = self.get_token(user)
            data['refresh'] = str(refresh)
            data['access'] = str(refresh.access_token)
        data['role'] = user.role
        data['school_id'] = str(user.school_id) if user.school_id else None
        data['must_change_password'] = user.must_change_password
        return data

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['role'] = user.role
        token['school_id'] = str(user.school_id) if user.school_id else None
        if user.role == 'student' and user.active_session_id:
            token['sid'] = str(user.active_session_id)
        return token



def _clean_school_type(value):
    """The school type as saved at sign-up. The centre type is saved exactly, so the price rule (an exact match)
    sees it; any other text stays as typed and is priced as a school."""
    from apps.schools.centres import TUTORIAL_CENTRE, is_centre_type
    value = (value or '').strip()
    return TUTORIAL_CENTRE if is_centre_type(value) else value

class OnboardSerializer(serializers.ModelSerializer):
    """Public endpoint for new school registration. Creates user + school atomically."""
    password = serializers.CharField(write_only=True, min_length=8, validators=[validate_password])
    username = serializers.CharField(required=False)
    email = serializers.EmailField(required=True)
    school_name = serializers.CharField(max_length=255, write_only=True)
    school_subdomain = serializers.CharField(max_length=50, write_only=True)
    school_type = serializers.CharField(max_length=100, write_only=True, required=False, allow_blank=True)
    school_address = serializers.CharField(max_length=500, write_only=True, required=False, allow_blank=True)
    school_state = serializers.CharField(max_length=100, write_only=True, required=False, allow_blank=True)
    school_lga = serializers.CharField(max_length=100, write_only=True, required=False, allow_blank=True)
    # How many students the school has. It is the first quote, before any student is added.
    school_students = serializers.IntegerField(write_only=True, min_value=1, max_value=100000)
    # The session and term the school is in now (for example 2026/2027, 1st Term). Billing finds the term dates
    # from them, so they must be right. Left out, today's date decides.
    school_session = serializers.CharField(max_length=20, write_only=True, required=False, allow_blank=True)
    school_term = serializers.ChoiceField(choices=['1st Term', '2nd Term', '3rd Term'], write_only=True,
                                          required=False, allow_blank=True)

    class Meta:
        model = User
        fields = ('username', 'email', 'password', 'first_name', 'last_name', 'phone',
                  'school_name', 'school_subdomain', 'school_type', 'school_address',
                  'school_state', 'school_lga', 'school_students', 'school_session', 'school_term')

    def validate_school_session(self, value):
        text = (value or '').strip()
        if not text:
            return ''
        match = re.fullmatch(r'(\d{4})/(\d{4})', text)
        if not match or int(match.group(2)) != int(match.group(1)) + 1:
            raise serializers.ValidationError('Write the session like 2026/2027.')
        return text

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError('A user with this email already exists.')
        return value

    def validate_school_subdomain(self, value):
        from apps.schools.serializers import clean_subdomain
        return clean_subdomain(value)

    def validate_school_state(self, value):
        """The state must come from the list the app already has, so billing can find its calendar."""
        from apps.locations.models import State
        name = (value or '').strip()
        if not name or not State.objects.exists():
            return name
        match = State.objects.filter(name__iexact=name).first()
        if match is None:
            raise serializers.ValidationError('Choose a state from the list.')
        return match.name

    def create(self, validated_data):
        from apps.schools.models import School

        # Every school pays online first: no trial, no free period. Until it pays, it is
        # `pending` and sees only its billing page.
        from apps.schools.session import guess_session_and_term, offset_for
        guessed_session, guessed_term = guess_session_and_term()
        session = validated_data.pop('school_session', '') or guessed_session
        term = validated_data.pop('school_term', '') or guessed_term
        school_data = {
            'current_academic_year': session,
            'current_term': term,
            # New schools follow the date. What was typed is kept as a shift, so it still holds next year.
            'session_auto': True,
            'session_offset': offset_for(session, term),
            'name': validated_data.pop('school_name'),
            'subdomain': validated_data.pop('school_subdomain'),
            'school_type': _clean_school_type(validated_data.pop('school_type', '')),
            'address': validated_data.pop('school_address', '') or '',
            'state': validated_data.pop('school_state', '') or '',
            'lga': validated_data.pop('school_lga', '') or '',
            'proprietor_name': f"{validated_data.get('first_name', '')} {validated_data.get('last_name', '')}".strip(),
            'proprietor_phone': validated_data.get('phone', '') or '',
            'declared_students': validated_data.pop('school_students', 0),
            'status': 'pending',
            'plan': 'basic',
            'trial_ends_at': None,
        }

        school = School.objects.create(**school_data)

        password = validated_data.pop('password')
        username = validated_data.pop('username', None) or validated_data.get('email', '').split('@')[0]
        base = username
        counter = 1
        while User.objects.filter(username=username).exists():
            username = f'{base}{counter}'
            counter += 1
        validated_data['username'] = username
        validated_data['role'] = 'school_admin'
        validated_data['school'] = school
        user = User(**validated_data)
        user.set_password(password)
        user.save()

        return user


class AdminCreateUserSerializer(serializers.ModelSerializer):
    """Admin-only endpoint for creating users with any role."""
    password = serializers.CharField(write_only=True, min_length=8, validators=[validate_password])
    username = serializers.CharField(required=False)
    email = serializers.EmailField(required=True)

    class Meta:
        model = User
        fields = ('username', 'email', 'password', 'first_name', 'last_name', 'phone', 'role', 'school')

    def validate_email(self, value):
        if User.objects.filter(email=value).exists():
            raise serializers.ValidationError('A user with this email already exists.')
        return value

    def validate_role(self, value):
        request = self.context.get('request')
        if request and request.user:
            caller_role = request.user.role
            if value == 'super_admin' and caller_role != 'super_admin':
                raise serializers.ValidationError('Only super_admin can create super_admin accounts.')
            if value == 'school_admin' and caller_role != 'super_admin':
                raise serializers.ValidationError('Only super_admin can create school_admin accounts.')
            if caller_role == 'school_admin' and value not in ('teacher', 'student', 'parent', 'bursary'):
                raise serializers.ValidationError('School admins can only create teacher, student, parent, or bursary accounts.')
        return value

    def validate_school(self, value):
        request = self.context.get('request')
        if request and request.user and request.user.role == 'school_admin':
            if value and value.pk != request.user.school_id:
                raise serializers.ValidationError('You can only create accounts in your own school.')
        return value

    def create(self, validated_data):
        password = validated_data.pop('password')
        request = self.context.get('request')
        if request and request.user.role != 'super_admin':
            validated_data['school'] = request.user.school     # never schoolless, never another's
        username = validated_data.pop('username', None) or validated_data.get('email', '').split('@')[0]
        base = username
        counter = 1
        while User.objects.filter(username=username).exists():
            username = f'{base}{counter}'
            counter += 1
        validated_data['username'] = username
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        return user


class SelfUpdateSerializer(serializers.ModelSerializer):
    """Fields a user may change on their own account."""
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'phone', 'avatar_url', 'photo_url', 'walkthrough_done')


class UserSerializer(serializers.ModelSerializer):
    class_name = serializers.SerializerMethodField()
    admission_no = serializers.SerializerMethodField()
    class_group = serializers.SerializerMethodField()
    guardian_name = serializers.SerializerMethodField()
    guardian_phone = serializers.SerializerMethodField()
    guardian_email = serializers.SerializerMethodField()
    student_status = serializers.SerializerMethodField()
    academic_year = serializers.SerializerMethodField()
    phone_verified = serializers.SerializerMethodField()
    email_verified = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            'id', 'username', 'email', 'first_name', 'last_name', 'phone', 'role',
            'is_active', 'must_change_password', 'walkthrough_done', 'school', 'school_id', 'avatar_url', 'photo_url',
            'date_of_birth', 'gender', 'lga_of_origin', 'state_of_origin',
            'admission_no', 'class_group', 'class_name', 'guardian_name',
            'guardian_phone', 'guardian_email', 'student_status', 'academic_year',
            'phone_verified', 'email_verified',
        )
        read_only_fields = (
            'id', 'username', 'email', 'role', 'is_active', 'must_change_password', 'walkthrough_done',
            'school', 'school_id',
        )

    def get_phone_verified(self, obj):
        return bool(obj.phone_verified_at and obj.phone)

    def get_email_verified(self, obj):
        return bool(obj.email_verified_at and obj.email)

    def get_class_name(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.class_group.name if sp and sp.class_group else None

    def get_admission_no(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.admission_no if sp else None

    def get_class_group(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return str(sp.class_group_id) if sp and sp.class_group_id else None

    def get_guardian_name(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.guardian_name if sp else None

    def get_guardian_phone(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.guardian_phone if sp else None

    def get_guardian_email(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.guardian_email if sp else None

    def get_student_status(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.student_status if sp else None

    def get_academic_year(self, obj):
        sp = getattr(obj, 'student_profile', None)
        return sp.academic_year if sp else None


class ChangePasswordSerializer(serializers.Serializer):
    """A signed-in user setting their own password, old one first."""

    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)

    def validate_current_password(self, value):
        if not self.context['request'].user.check_password(value):
            raise serializers.ValidationError('That is not your current password.')
        return value

    def validate_new_password(self, value):
        user = self.context['request'].user
        validate_password(value, user)
        if user.check_password(value):
            raise serializers.ValidationError('Choose a password you have not used here before.')
        return value

    def save(self):
        user = self.context['request'].user
        user.set_password(self.validated_data['new_password'])
        user.must_change_password = False
        user.save(update_fields=['password', 'must_change_password'])
        return user


class GenerateAdminLoginSerializer(serializers.Serializer):
    """A new platform admin, made from an email address. The server makes the password."""

    email = serializers.EmailField()
    first_name = serializers.CharField(required=False, allow_blank=True, max_length=150)
    last_name = serializers.CharField(required=False, allow_blank=True, max_length=150)

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('A user with this email already exists.')
        return value
