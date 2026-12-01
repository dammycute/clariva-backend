from django.db import models
from django.db.models import Q
from apps.base.models import BaseUUIDModel

# The only marks a user may enter. Everything else on a grade is worked out by the server.
MARKS = ('ca1', 'ca2', 'assignment', 'exam')

# A row with none of these filled in is not a result: no report card line, nothing to submit.
HAS_MARKS = Q(ca1__isnull=False) | Q(ca2__isnull=False) | Q(assignment__isnull=False) | Q(exam__isnull=False)


def config_for_school(school_id):
    """The school's grading settings, read fresh so a saved change applies at once.

    A school that has never opened its grading settings is still marked on the defaults, so a
    mark always gets a letter (which is what the mark limits already use).
    """
    from apps.schools.models import DEFAULT_COMPONENTS, DEFAULT_GRADE_BOUNDARIES, GradingConfig

    if not school_id:
        return None
    config = GradingConfig.objects.filter(school_id=school_id).first()
    if config is not None:
        return config
    return GradingConfig(components=DEFAULT_COMPONENTS, grade_boundaries=DEFAULT_GRADE_BOUNDARIES)


class Grade(BaseUUIDModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey('accounts.User', on_delete=models.CASCADE)
    subject = models.ForeignKey('exams.Subject', on_delete=models.CASCADE)
    term = models.CharField(max_length=20)
    academic_year = models.CharField(max_length=20)
    ca1 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    ca2 = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    assignment = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    exam = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    total = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    grade = models.CharField(max_length=2, null=True, blank=True)
    scores = models.JSONField(default=dict, blank=True, help_text='Deprecated — use ca1, ca2, assignment, exam')
    results_status = models.CharField(max_length=20, default='draft', choices=[
        ('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('rejected', 'Rejected'),
    ])
    submitted_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='submitted_grades')
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_grades')
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_note = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ['student', 'subject', 'term', 'academic_year']

    def recalculate(self):
        """The total and grade letter always follow the marks and the school's grading settings.

        A blank mark is not a zero: when no mark at all has been entered, the total stays empty.
        """
        entered = [getattr(self, field) for field in MARKS if getattr(self, field) is not None]
        self.total = sum(entered) if entered else None
        self.grade = None
        config = config_for_school(self.school_id)
        if self.total is not None and config is not None:
            self.grade = config.get_grade(float(self.total))

    def save(self, *args, **kwargs):
        fields = kwargs.get('update_fields')
        # A save that names its fields and changes no mark (approval, for one) must not rework a
        # result with whatever the grading settings say today.
        if fields is None or set(fields) & set(MARKS):
            self.recalculate()
            if fields is not None:
                kwargs['update_fields'] = set(fields) | {'total', 'grade'}
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.student.get_full_name()} - {self.subject.name} - {self.term}'
