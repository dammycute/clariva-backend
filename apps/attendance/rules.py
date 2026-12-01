"""Who may mark or correct attendance, and for which day (owner rule R7)."""
from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.permissions import ADMIN_ROLES

TEACHER_DAYS = 7


def check_may_mark(user, class_group, day):
    today = timezone.localdate()
    if day > today:
        raise ValidationError({'date': 'Attendance cannot be marked for a day that has not come.'})
    if user.role in ADMIN_ROLES:
        return
    if user.role != 'teacher' or class_group is None or class_group.form_teacher_id != user.id:
        raise PermissionDenied('You can only mark attendance for your own class.')
    if day < today - timedelta(days=TEACHER_DAYS):
        raise PermissionDenied(
            f'Teachers can change the last {TEACHER_DAYS} days. Ask the school admin to correct an older day.')
