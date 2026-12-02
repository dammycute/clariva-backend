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
