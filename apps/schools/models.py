from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
from fernet_fields import EncryptedCharField, EncryptedTextField

from apps.base.models import BaseUUIDModel
from apps.classes.models import SECTION_CHOICES

TERM_CHOICES = [
    ('1st Term', '1st Term'),
    ('2nd Term', '2nd Term'),
    ('3rd Term', '3rd Term'),
]

DEFAULT_GRADE_BOUNDARIES = [
    {"name": "A1", "min_pct": 75}, {"name": "B2", "min_pct": 70},
    {"name": "B3", "min_pct": 65}, {"name": "C4", "min_pct": 60},
    {"name": "C5", "min_pct": 55}, {"name": "C6", "min_pct": 50},
    {"name": "D7", "min_pct": 45}, {"name": "E8", "min_pct": 40},
    {"name": "F9", "min_pct": 0},
]

PREDEFINED_COMPONENTS = [
    {"key": "ca1", "default_label": "CA 1", "default_max": 10},
    {"key": "ca2", "default_label": "CA 2", "default_max": 10},
    {"key": "assignment", "default_label": "Assignment", "default_max": 10},
    {"key": "exam", "default_label": "Exam", "default_max": 70},
]

DEFAULT_COMPONENTS = [
    {"key": "ca1", "label": "CA 1", "max": 10, "enabled": True},
    {"key": "ca2", "label": "CA 2", "max": 10, "enabled": True},
    {"key": "assignment", "label": "Assignment", "max": 10, "enabled": True},
    {"key": "exam", "label": "Exam", "max": 70, "enabled": True},
]


class GradingMethods:
    """What a set of components and grade boundaries can answer. Shared by every scale."""
    components = ()
    grade_boundaries = ()

    @property
    def total_possible(self):
        return sum(c['max'] for c in self.components if c.get('enabled', True))

    @property
    def total_ca(self):
        return sum(c['max'] for c in self.components
                    if c.get('enabled', True) and c.get('key') != 'exam')

    def get_grade(self, score: float) -> str:
        if not self.grade_boundaries or self.total_possible == 0:
            return '\u2014'
        pct = (score / self.total_possible) * 100
        for g in sorted(self.grade_boundaries, key=lambda x: x['min_pct'], reverse=True):
            if pct >= g['min_pct']:
                return g['name']
        return self.grade_boundaries[-1]['name'] if self.grade_boundaries else '\u2014'


# Starting scales by section. Secondary has none of its own: it uses the school's default
# (DEFAULT_COMPONENTS and DEFAULT_GRADE_BOUNDARIES above). A school or an education adviser
# should check these before launch. Early years has no marks until comment reports exist.
PRIMARY_COMPONENTS = [
    {"key": "ca1", "label": "CA 1", "max": 20, "enabled": True},
    {"key": "ca2", "label": "CA 2", "max": 20, "enabled": True},
    {"key": "assignment", "label": "Assignment", "max": 0, "enabled": False},
    {"key": "exam", "label": "Exam", "max": 60, "enabled": True},
]
PRIMARY_GRADE_BOUNDARIES = [
    {"name": "A", "min_pct": 70}, {"name": "B", "min_pct": 60}, {"name": "C", "min_pct": 50},
    {"name": "D", "min_pct": 40}, {"name": "E", "min_pct": 30}, {"name": "F", "min_pct": 0},
]
EARLY_YEARS_COMPONENTS = [
    {"key": c["key"], "label": c["label"], "max": 0, "enabled": False} for c in DEFAULT_COMPONENTS
]


class GradingConfig(GradingMethods, BaseUUIDModel):
    school = models.OneToOneField('schools.School', on_delete=models.CASCADE, related_name='grading_config')
    components = models.JSONField(default=list, help_text='[{"key":"ca1","label":"CA 1","max":30,"enabled":true},...]')
    grade_boundaries = models.JSONField(default=list, help_text='[{"name":"A1","min_pct":75},...]')

    class Meta:
        verbose_name = 'Grading Configuration'

    def __str__(self):
        return f'{self.school.name} Grading'


class SectionGrading(GradingMethods, BaseUUIDModel):
    """A school's own scale for one section (early years, primary ...). Without one, the
    section's starting scale applies (see apps.schools.grading)."""
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='section_gradings')
    section = models.CharField(max_length=20, choices=SECTION_CHOICES)
    components = models.JSONField(default=list)
    grade_boundaries = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['school', 'section'], name='unique_section_grading_per_school'),
        ]

    def __str__(self):
        return f'{self.school.name} {self.section} grading'


class School(BaseUUIDModel):
    name = models.CharField(max_length=255)
    subdomain = models.CharField(max_length=100, unique=True)
    logo_url = models.URLField(null=True, blank=True)
    accent_color = models.CharField(max_length=7, default='#1A7A4A')
    address = EncryptedTextField(null=True, blank=True)
    lga = models.CharField(max_length=100, null=True, blank=True)
    state = models.CharField(max_length=100, null=True, blank=True)
    school_type = models.CharField(max_length=100, null=True, blank=True)
    proprietor_name = EncryptedCharField(max_length=255, null=True, blank=True)
    proprietor_phone = EncryptedCharField(max_length=20, null=True, blank=True)
    current_term = models.CharField(max_length=50, choices=TERM_CHOICES, default='1st Term')
    current_academic_year = models.CharField(max_length=20, default='2025/2026')
    # Automatic: the session and term follow the date (apps.schools.session). The offset is in whole terms.
    session_auto = models.BooleanField(default=False)
    session_offset = models.IntegerField(default=0)
    session_changed_on = models.DateField(null=True, blank=True)
    plan = models.CharField(max_length=50, default='trial')
    # A student can be signed in on one device at a time.
    single_device_students = models.BooleanField(default=True)
    status = models.CharField(max_length=20, default='active')
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    # Billing (apps.billing). `paid_blocks` is what the school has bought for the current
    # term; `access_until` is copied from the latest payment and never recalculated.
    paid_blocks = models.PositiveIntegerField(default=0)
    access_until = models.DateField(null=True, blank=True)
    # The count given at onboarding, used for the first quote until real students are added.
    declared_students = models.PositiveIntegerField(default=0)
    # Setup steps that cannot be worked out from data (the term was confirmed, the sign-in details were
    # handed out): {'handout': True}. The rest of the checklist is read from real records.
    setup_marks = models.JSONField(default=dict, blank=True)
    # Which optional kinds of email and text the school lets go to families: {'school_life': True, 'fees': True}.
    # Off until the school switches them on.
    message_settings = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def portal_url(self):
        """Where this school's own portal lives, or '' when no domain is configured."""
        from django.conf import settings
        domain = (getattr(settings, 'PLATFORM_DOMAIN', '') or '').strip()
        if not domain or not self.subdomain:
            return ''
        return f'https://{self.subdomain}.{domain}'

    def __str__(self):
        return self.name


class BackupFile(BaseUUIDModel):
    """One backup made in the background. The file itself lives in the bucket; this row says how far it got.

    The passphrase is kept sealed (encrypted with the server key) only until the worker has used it, then wiped.
    """
    STATUS = [('waiting', 'Waiting'), ('done', 'Done'), ('failed', 'Failed')]
    school = models.ForeignKey(School, on_delete=models.CASCADE, related_name='backup_files')
    requested_by = models.ForeignKey('accounts.User', null=True, on_delete=models.SET_NULL, related_name='+')
    status = models.CharField(max_length=10, choices=STATUS, default='waiting')
    object_key = models.CharField(max_length=300, blank=True)
    size = models.PositiveIntegerField(default=0)
    reason = models.CharField(max_length=200, blank=True)
    sealed_passphrase = EncryptedCharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
