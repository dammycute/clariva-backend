from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .access import may_enter_marks
from .models import HAS_MARKS, Grade

APPROVAL_ROLES = {'principal', 'school_admin', 'super_admin'}
REOPEN_ROLES = {'principal', 'school_admin'}
SUBMISSION_ROLES = {'teacher', 'principal', 'school_admin', 'super_admin'}


class GradeService:

    @staticmethod
    def _base_filter(class_id, subject_id, term, academic_year, school):
        if not all([class_id, subject_id, term, academic_year]):
            raise ValidationError('class_id, subject_id, term, and academic_year are required.')
        return Grade.objects.filter(
            student__student_profile__class_group_id=class_id,
            subject_id=subject_id,
            term=term,
            academic_year=academic_year,
            school=school,
        )

    @staticmethod
    def _change(rows, **values):
        """Set the same values on many grades, one save each.

        A bulk ``update()`` skips signals, so the activity log would show nothing.
        """
        with transaction.atomic():
            grades = list(rows.select_for_update(of=('self',)))
            for grade in grades:
                for field, value in values.items():
                    setattr(grade, field, value)
                grade.save(update_fields=list(values))
        return len(grades)

    @staticmethod
    def _class_and_subject(class_id, subject_id, user):
        """The class and subject must belong to the signed-in user's school."""
        from apps.classes.models import Class
        from apps.exams.models import Subject

        try:
            cls = Class.objects.get(pk=class_id, school=user.school)
            subject = Subject.objects.get(pk=subject_id, school=user.school)
        except (Class.DoesNotExist, Subject.DoesNotExist, DjangoValidationError, ValueError):
            raise PermissionDenied('That class or subject is not part of your school.')
        return cls, subject

    @staticmethod
    def submit_class(user, class_id, subject_id, term, academic_year):
        if user.role not in SUBMISSION_ROLES:
            raise PermissionDenied('Only teaching staff can submit grades.')
        cls, subject = GradeService._class_and_subject(class_id, subject_id, user)
        if not may_enter_marks(user, subject, class_obj=cls):
            raise PermissionDenied('You do not teach this subject or class.')
        qs = GradeService._base_filter(class_id, subject_id, term, academic_year, user.school)
        # A row with no marks yet has nothing to send for review.
        updated = GradeService._change(
            qs.filter(HAS_MARKS).exclude(results_status='approved'),
            results_status='submitted', submitted_by=user, submitted_at=timezone.now(),
        )
        return {'submitted': updated}

    @staticmethod
    def approve_class(user, class_id, subject_id, term, academic_year):
        if user.role not in APPROVAL_ROLES:
            raise PermissionDenied('Only principals or admins can approve grades.')
        GradeService._class_and_subject(class_id, subject_id, user)
        qs = GradeService._base_filter(class_id, subject_id, term, academic_year, user.school)
        updated = GradeService._change(
            qs.filter(results_status='submitted'),
            results_status='approved', approved_by=user, approved_at=timezone.now(),
        )
        return {'approved': updated}

    @staticmethod
    def reject_class(user, class_id, subject_id, term, academic_year, note=''):
        if user.role not in APPROVAL_ROLES:
            raise PermissionDenied('Only principals or admins can reject grades.')
        cls, subject = GradeService._class_and_subject(class_id, subject_id, user)
        qs = GradeService._base_filter(class_id, subject_id, term, academic_year, user.school)
        updated = GradeService._change(
            qs.filter(results_status='submitted'),
            results_status='rejected', rejection_note=note,
        )
        if updated:
            from apps.messaging import events
            events.safely(events.marks_returned_for, subject, cls, user, 'sent back', term, note)     # E4
        return {'rejected': updated}

    @staticmethod
    def reopen_class(user, class_id, subject_id, term, academic_year, reason=''):
        """Send approved marks back to the teacher, with a reason that is kept (decision D11)."""
        if user.role not in REOPEN_ROLES:
            raise PermissionDenied('Only a principal or school admin can reopen approved marks.')
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError('Say why the marks are being reopened.')
        cls, subject = GradeService._class_and_subject(class_id, subject_id, user)
        qs = GradeService._base_filter(class_id, subject_id, term, academic_year, user.school)
        updated = GradeService._change(
            qs.filter(results_status='approved'),
            results_status='rejected', approved_by=None, approved_at=None,
            rejection_note=f'Reopened by {user.get_full_name() or user.email}: {reason}',
        )
        if updated:
            from apps.messaging import events
            events.safely(events.marks_returned_for, subject, cls, user, 'reopened', term, reason)    # E4
        return {'reopened': updated}
