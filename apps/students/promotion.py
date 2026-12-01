"""Moving students to another class: preview, confirm, record and undo (finding P1-05).

Only active students move, all in one transaction. A second identical request moves nobody, so
it is safe to repeat. Each promotion is kept as a ``PromotionBatch`` with who moved from where.

Undo puts everyone in a batch back, or nobody. It is refused once anyone has moved again or has
newer marks, attendance, exam attempts, report cards or payments. Fee bills raised for the new
class are *not* removed: only the bursar changes fees.
"""
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class
from apps.exams.models import ExamSession, ReportCard
from apps.fees.models import FeePayment
from apps.fees.services import FeeService
from apps.grades.models import HAS_MARKS, Grade
from .models import PromotionBatch, StudentProfile

MAX_STUDENTS = 500


class CannotUndo(APIException):
    status_code = 409


def _plan(school, student_ids, target_class_id):
    """Check the request and sort the students into those who move and those who stay."""
    if not isinstance(student_ids, list) or not 0 < len(student_ids) <= MAX_STUDENTS or not target_class_id:
        raise ValidationError({'error': f'Choose a class and between 1 and {MAX_STUDENTS} students.'})
    try:
        wanted = {uuid.UUID(str(s)) for s in student_ids}
        target = Class.objects.filter(pk=uuid.UUID(str(target_class_id)), school=school).first()
    except ValueError:
        raise ValidationError({'error': 'Choose students and a class from your school.'})
    if target is None:
        raise ValidationError({'error': 'Choose a class from your school.'})
    students = list(User.objects.filter(id__in=wanted, school=school, role='student'))
    if len(students) != len(wanted):
        raise ValidationError({'error': 'Some of those students are not in your school. Nobody was moved.'})

    profiles = {p.user_id: p for p in StudentProfile.objects.select_for_update(of=('self',))
                .filter(user__in=students).select_related('class_group')}
    moving, staying = [], []
    for student in sorted(students, key=lambda s: s.get_full_name().lower()):
        profile = profiles.get(student.pk)
        if profile is None:
            reason = 'Has no student record.'
        elif str(profile.student_status).lower() != 'active':
            reason = f'Not active ({profile.student_status}).'
        elif profile.class_group_id == target.pk:
            reason = f'Already in {target.name}.'
        else:
            moving.append((student, profile))
            continue
        staying.append({'id': str(student.pk), 'name': student.get_full_name(), 'reason': reason})
    return target, moving, staying


def _person(student, profile):
    return {'id': str(student.pk), 'name': student.get_full_name(),
            'from_class': profile.class_group.name if profile.class_group else None}


@transaction.atomic
def preview(school, student_ids, target_class_id):
    target, moving, staying = _plan(school, student_ids, target_class_id)
    return {
        'target_class': target.name,
        'moving': [_person(*pair) for pair in moving],
        'staying': staying,
        'new_class_fees': FeeService.class_fees(school, target),
    }


@transaction.atomic
def promote(user, student_ids, target_class_id):
    school = user.school
    target, moving, staying = _plan(school, student_ids, target_class_id)
    batch = None
    if moving:
        batch = PromotionBatch.objects.create(
            school=school, target_class=target, created_by=user, created_at=timezone.now(),
            moves=[{'student': str(s.pk),
                    'from_class': str(p.class_group_id) if p.class_group_id else None}
                   for s, p in moving])
        for _, profile in moving:
            profile.class_group = target
            profile.save(update_fields=['class_group'])
        for student in User.objects.filter(pk__in=[s.pk for s, _ in moving]):
            FeeService.invoice_student(student)
    return {'promoted': len(moving), 'staying': staying, 'batch': str(batch.pk) if batch else None}


def _newer_records(batch, ids):
    since, day = batch.created_at, timezone.localdate(batch.created_at)
    checks = (
        ('marks', Grade.objects.filter(HAS_MARKS, student_id__in=ids, created_at__gt=since)),
        ('attendance in the new class', Attendance.objects.filter(
            student_id__in=ids, class_group_id=batch.target_class_id, date__gte=day)),
        ('exam attempts', ExamSession.objects.filter(student_id__in=ids, started_at__gt=since)),
        ('report cards', ReportCard.objects.filter(student_id__in=ids, generated_at__gt=since)),
        ('payments', FeePayment.objects.filter(invoice__student_id__in=ids, created_at__gt=since)),
    )
    return [name for name, rows in checks if rows.exists()]


@transaction.atomic
def undo(user, batch_id):
    try:
        batch = PromotionBatch.objects.select_for_update().filter(
            pk=uuid.UUID(str(batch_id)), school=user.school).first()
    except ValueError:
        batch = None
    if batch is None:
        raise ValidationError({'error': 'That promotion was not found.'})
    if batch.undone_at:
        raise ValidationError({'error': 'That promotion has already been undone.'})
    came_from = {uuid.UUID(m['student']): m['from_class'] for m in batch.moves}
    profiles = list(StudentProfile.objects.select_for_update().filter(user_id__in=came_from))
    if len(profiles) != len(came_from) or any(p.class_group_id != batch.target_class_id for p in profiles):
        raise CannotUndo('Some of these students have been moved since, so this cannot be undone.')
    newer = _newer_records(batch, list(came_from))
    if newer:
        raise CannotUndo(f'There are newer {", ".join(newer)} for these students, so this cannot be '
                         'undone. Move students one at a time instead.')
    classes = {str(c) for c in Class.objects.filter(school=user.school).values_list('pk', flat=True)}
    if any(old and old not in classes for old in came_from.values()):
        raise CannotUndo('One of the old classes no longer exists, so this cannot be undone.')
    for profile in profiles:
        profile.class_group_id = came_from[profile.user_id]
        profile.save(update_fields=['class_group'])
    batch.undone_at, batch.undone_by = timezone.now(), user
    batch.save(update_fields=['undone_at', 'undone_by'])
    return {'restored': len(profiles),
            'note': 'Fee bills raised for the new class were not removed. Ask the bursar to check them.'}


def recent(school, limit=10):
    rows = (PromotionBatch.objects.filter(school=school)
            .select_related('target_class', 'created_by').order_by('-created_at')[:limit])
    return [{
        'id': str(b.pk), 'target_class': b.target_class.name if b.target_class else None,
        'count': len(b.moves), 'created_at': b.created_at.isoformat(),
        'created_by': b.created_by.get_full_name() if b.created_by else None,
        'undone': b.undone_at is not None,
    } for b in rows]
