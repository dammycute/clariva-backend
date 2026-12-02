from django.db import models
from fernet_fields import EncryptedCharField, EncryptedEmailField

from apps.base.models import BaseUUIDModel


class StudentProfile(BaseUUIDModel):
    user = models.OneToOneField(
        'accounts.User',
        on_delete=models.CASCADE,
        related_name='student_profile'
    )
    school = models.ForeignKey(
        'schools.School',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text='Denormalized from user.school for direct querying',
    )
    # The school's own number. Unique inside a school; two schools may use the same text.
    admission_no = models.CharField(max_length=50, null=True, blank=True)
    class_group = models.ForeignKey(
        'classes.Class',
        on_delete=models.SET_NULL,
        null=True, blank=True
    )
    guardian_name = EncryptedCharField(max_length=255, null=True, blank=True)
    guardian_phone = EncryptedCharField(max_length=20, null=True, blank=True)
    guardian_email = EncryptedEmailField(null=True, blank=True)
    student_status = models.CharField(max_length=20, default='active')
    academic_year = models.CharField(max_length=20, null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['school', 'admission_no'],
                                    condition=models.Q(admission_no__isnull=False),
                                    name='unique_admission_no_per_school'),
        ]

    def __str__(self):
        return f'Profile — {self.user.get_full_name()}'


class PromotionBatch(BaseUUIDModel):
    """One promotion: who moved, from which class. Kept so it can be seen and undone."""
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    target_class = models.ForeignKey('classes.Class', on_delete=models.SET_NULL, null=True, blank=True)
    moves = models.JSONField(help_text='[{"student": id, "from_class": id or null}]')
    created_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')
    created_at = models.DateTimeField()
    undone_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='+')

    def __str__(self):
        return f'{len(self.moves)} students, {self.created_at:%d %b %Y}'
