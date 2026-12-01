"""Records that hold history cannot be deleted (owner rule R8).

Deleting a person, subject or school removes everything that points at it. This stops that at
the model, so it holds for the website, the API, the Django admin and the command line. People
with history are archived and blocked instead (``archive_student`` / ``archive_staff``).

shortcut: ``_raw_delete`` and hand-written SQL skip signals; nothing here uses them.
"""
from django.db.models import Q
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from rest_framework import status
from rest_framework.exceptions import APIException

from apps.accounts.access_status import STAFF_BLOCKED, STUDENT_BLOCKED, set_access
from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.audit.models import ActivityLog
from apps.billing.models import Payment
from apps.classes.models import Class
from apps.exams.models import Exam, ExamAnswer, ExamSession, Question, ReportCard, Subject
from apps.fees.models import FeeInvoice, FeeInvoiceItem, FeePayment
from apps.grades.models import HAS_MARKS, Grade
from apps.schools.models import School


class HistoryProtected(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = 'has_history'
    default_detail = 'This has records, so it cannot be deleted.'


def _with_money(bills):
    return bills.filter(
        Q(amount_paid__gt=0) | Q(payments__isnull=False) | Q(items__amount_paid__gt=0))


def person_has_history(user):
    if user.role == 'student':
        records = (
            Grade.objects.filter(HAS_MARKS, student=user),
            Attendance.objects.filter(student=user),
            ReportCard.objects.filter(student=user),
            ExamSession.objects.filter(student=user),
            _with_money(FeeInvoice.objects.filter(student=user)),
        )
    elif user.role == 'parent':
        return False
    else:
        records = (
            Attendance.objects.filter(marked_by=user),
            Grade.objects.filter(Q(submitted_by=user) | Q(approved_by=user)),
            ReportCard.objects.filter(released_by=user),
            FeePayment.objects.filter(recorded_by=user),
            ActivityLog.objects.filter(user=user),
        )
    return any(rows.exists() for rows in records)


def school_has_history(school):
    return any(rows.exists() for rows in (
        Grade.objects.filter(HAS_MARKS, school=school),
        Attendance.objects.filter(school=school),
        ReportCard.objects.filter(school=school),
        ExamSession.objects.filter(school=school),
        _with_money(FeeInvoice.objects.filter(school=school)),
        Payment.objects.filter(school=school, status='paid'),
    ))


def archive_student(user):
    """Keep every record, and stop the sign-in through the status."""
    profile = getattr(user, 'student_profile', None)
    if profile is None:
        set_access(user, False)
    elif str(profile.student_status or '').lower() not in STUDENT_BLOCKED:
        profile.student_status = 'withdrawn'
        profile.save(update_fields=['student_status'])


def archive_staff(user):
    profiles = [p for p in (getattr(user, n, None) for n in ('teacher_profile', 'staff_profile')) if p]
    for profile in profiles:
        if str(profile.status or '').lower() not in STAFF_BLOCKED:
            profile.status = 'inactive'
            profile.save(update_fields=['status'])
    if not profiles:
        set_access(user, False)


RULES = {
    User: (person_has_history,
           'This person has records, so they cannot be deleted. Make them inactive instead.'),
    School: (school_has_history,
             'This school has records, so it cannot be deleted. Suspend it instead.'),
    Subject: (lambda s: Grade.objects.filter(HAS_MARKS, subject=s).exists(),
              'This subject has marks, so it cannot be deleted. Deleting it would delete the marks.'),
    Class: (lambda c: c.studentprofile_set.exists() or Attendance.objects.filter(class_group=c).exists(),
            'This class has students or attendance, so it cannot be deleted.'),
    Exam: (lambda e: ExamSession.objects.filter(exam=e).exists(),
           'Students have taken this exam. Archive it instead of deleting it.'),
    Question: (lambda q: ExamAnswer.objects.filter(question=q).exists(),
               'Students have answered this question, so it cannot be deleted.'),
    FeeInvoice: (lambda i: i.amount_paid > 0 or i.payments.exists()
                 or FeeInvoiceItem.objects.filter(invoice=i, amount_paid__gt=0).exists(),
                 'Money has been recorded on this bill, so it cannot be deleted.'),
}


@receiver(pre_delete, dispatch_uid='protect_history')
def protect_history(sender, instance, origin=None, **kwargs):
    # Deleting a whole school is judged once, by the school's own rule: a trial school's admin
    # and class list are not records worth keeping on their own. ``origin`` is what was deleted.
    if sender is not School and (isinstance(origin, School) or getattr(origin, 'model', None) is School):
        return
    rule = RULES.get(sender)
    if rule and rule[0](instance):
        raise HistoryProtected(rule[1])
