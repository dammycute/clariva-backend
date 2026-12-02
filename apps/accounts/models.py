import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models
from fernet_fields import EncryptedCharField, EncryptedDateField

from apps.base.models import BaseUUIDModel
from apps.base.encryption import hash_value

ROLE_CHOICES = [
    ('super_admin', 'Super Admin'),
    ('school_admin', 'School Admin'),
    ('admin_officer', 'Admin Officer'),
    ('principal', 'Principal'),
    ('teacher', 'Teacher'),
    ('bursary', 'Bursary'),
    ('student', 'Student'),
    ('parent', 'Parent'),
]


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, null=True, blank=True)
    phone = EncryptedCharField(max_length=20, null=True, blank=True)
    # The phone in +234 form as a keyed fingerprint (the phone itself is encrypted, so it cannot be searched),
    # and when a code sent to it was confirmed. Only a confirmed phone can sign in.
    phone_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='school_admin')
    avatar_url = models.URLField(null=True, blank=True)
    photo_url = models.URLField(null=True, blank=True)
    date_of_birth = EncryptedDateField(null=True, blank=True)
    gender = models.CharField(max_length=10, null=True, blank=True)
    lga_of_origin = EncryptedCharField(max_length=100, null=True, blank=True)
    state_of_origin = EncryptedCharField(max_length=100, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    # True on accounts made with a generated password: the console asks for a new one
    # before it lets them in.
    must_change_password = models.BooleanField(default=False)
    last_login = models.DateTimeField(null=True, blank=True)
    # One device at a time for students (see accounts/sessions.py).
    active_session_id = models.UUIDField(null=True, blank=True, editable=False)
    session_device_id = models.CharField(max_length=64, blank=True, default='', editable=False)
    session_device = models.CharField(max_length=120, blank=True, default='', editable=False)
    session_started_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Platform admins: whether to email them about missing term dates. On for every new admin.
    receives_calendar_reminders = models.BooleanField(default=True)
    # The first sign-in guide, finished or skipped. Nullable so code deployed before this column
    # existed can still create users while a release is in progress.
    walkthrough_done = models.BooleanField(null=True, blank=True, default=False)

    def __str__(self):
        name = self.get_full_name() or self.username or self.email or 'Unnamed'
        return f'{name} ({self.role})'

    class Meta(AbstractUser.Meta):
        ordering = ['username']
        constraints = [
            # A confirmed phone number belongs to one account only, so signing in by phone is unambiguous.
            models.UniqueConstraint(fields=['phone_hash'], condition=models.Q(phone_verified_at__isnull=False) & ~models.Q(phone_hash=''),
                                    name='unique_verified_phone'),
        ]


class StudentAccessCode(BaseUUIDModel):
    student = models.OneToOneField(User, on_delete=models.CASCADE, related_name='access_code_link')
    # Encrypted, so it cannot be searched or unique: code_hash does both.
    code = EncryptedCharField(max_length=12)
    code_hash = models.CharField(max_length=64, unique=True, db_index=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        self.code_hash = hash_value(self.code)
        super().save(*args, **kwargs)

    def __str__(self):
        return f'Access code — {self.student.get_full_name()}'
