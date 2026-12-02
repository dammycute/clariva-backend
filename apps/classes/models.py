from django.db import models
from apps.base.models import BaseUUIDModel

SECTION_CHOICES = [
    ('early_years', 'Early years'),
    ('primary', 'Primary'),
    ('junior_secondary', 'Junior secondary'),
    ('senior_secondary', 'Senior secondary'),
]


class Level(BaseUUIDModel):
    """A level (year group) a school teaches, such as Nursery 2, Primary 4 or JSS1.

    Saved for each school, so no screen needs its own typed list. `name` is the text stored in
    `year_group` on classes, subjects and fee items. `next_level` is where promotion leads.
    """
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='levels')
    section = models.CharField(max_length=20, choices=SECTION_CHOICES)
    name = models.CharField(max_length=20)
    order = models.PositiveIntegerField(default=0)
    next_level = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='previous_levels')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ('order', 'name')
        constraints = [
            models.UniqueConstraint(fields=['school', 'name'], name='unique_level_name_per_school'),
        ]

    def __str__(self):
        return self.name


class Class(BaseUUIDModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    year_group = models.CharField(max_length=20, null=True, blank=True)
    arm = models.CharField(max_length=10, null=True, blank=True)
    form_teacher = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True)
    academic_year = models.CharField(max_length=20, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ('year_group', 'arm')
        verbose_name_plural = 'classes'
        constraints = [
            models.UniqueConstraint(fields=['school', 'name', 'academic_year'], name='unique_class_per_school_year'),
        ]


class TeachingAssignment(BaseUUIDModel):
    """One teacher for one subject in one class: the exception to the subject's own teacher.

    `Subject.teacher` stays the default teacher for every class of that year group. A row here
    gives one class its own teacher for the subject. When a class has any row for a subject,
    only those teachers teach it; a class with none uses the default (see apps.teaching).
    """
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    teacher = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='teaching_assignments')
    subject = models.ForeignKey('exams.Subject', on_delete=models.CASCADE, related_name='teaching_assignments')
    class_group = models.ForeignKey(Class, on_delete=models.CASCADE, related_name='teaching_assignments')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('class_group__name', 'subject__name')
        constraints = [
            models.UniqueConstraint(fields=['teacher', 'subject', 'class_group'],
                                    name='unique_teacher_subject_class'),
        ]

    def __str__(self):
        return f'{self.teacher_id} teaches {self.subject_id} in {self.class_group_id}'


class SubjectGroup(BaseUUIDModel):
    """An optional named set of subjects for a year group, such as Science in SS1 (decision D4).

    Applying a group ticks its subjects for chosen students (StudentSubject rows).
    """
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    name = models.CharField(max_length=60)
    year_group = models.CharField(max_length=20)
    subjects = models.ManyToManyField('exams.Subject', related_name='groups', blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('year_group', 'name')
        constraints = [
            models.UniqueConstraint(fields=['school', 'year_group', 'name'], name='unique_subject_group'),
        ]

    def __str__(self):
        return f'{self.name} ({self.year_group})'
