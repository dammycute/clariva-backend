"""What each role needs to see first when they sign in (plan S17, section 4.6).

One answer per role, worked out from real records of the person's own school and the school's
current term. Nothing here changes anything; it only counts and lists.
"""
from decimal import Decimal

from django.db.models import Count, Max, Sum
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

APPROVERS = ('school_admin', 'admin_officer', 'principal')


def _approval_queue(school):
    from apps.grades.models import Grade
    rows = (Grade.objects.filter(school=school, results_status='submitted', term=school.current_term,
                                 academic_year=school.current_academic_year)
            .values('student__student_profile__class_group_id', 'student__student_profile__class_group__name',
                    'subject_id', 'subject__name')
            .annotate(students=Count('id'), sent=Max('submitted_at')).order_by('student__student_profile__class_group__name', 'subject__name'))
    return [{
        'class_id': str(r['student__student_profile__class_group_id']) if r['student__student_profile__class_group_id'] else None,
        'class_name': r['student__student_profile__class_group__name'] or 'No class',
        'subject_id': str(r['subject_id']), 'subject_name': r['subject__name'],
        'students': r['students'], 'sent': r['sent'].isoformat() if r['sent'] else None,
    } for r in rows]


def _leaders(user, school):
    from apps.classes.models import Class
    from apps.exams.models import ReportCard
    from apps.students.models import StudentProfile
    out = {
        'waiting': _approval_queue(school),
        'cards_to_release': ReportCard.objects.filter(school=school, term=school.current_term,
                                                      academic_year=school.current_academic_year, is_released=False).count(),
    }
    if user.role in ('school_admin', 'admin_officer'):
        out['attention'] = {
            'students_without_class': StudentProfile.objects.filter(school=school, class_group__isnull=True).count(),
            'classes_without_form_teacher': Class.objects.filter(school=school, form_teacher__isnull=True).count(),
        }
    return out


def _teacher(user, school):
    from apps.attendance.models import Attendance
    from apps.exams.models import Exam
    from apps.grades.models import Grade
    from apps.teaching import classes_taught_by, marks_visible_to, subjects_taught_by
    today = timezone.localdate()
    term = {'term': school.current_term, 'academic_year': school.current_academic_year}
    classes = list(classes_taught_by(user).order_by('name'))
    taken = set(Attendance.objects.filter(school=school, date=today, class_group__in=classes).values_list('class_group_id', flat=True))
    mine = Grade.objects.filter(marks_visible_to(user), school=school, **term)
    drafts = (mine.filter(results_status='draft').exclude(ca1__isnull=True, ca2__isnull=True, assignment__isnull=True, exam__isnull=True)
              .values('student__student_profile__class_group_id').annotate(n=Count('id')))
    draft_by_class = {r['student__student_profile__class_group_id']: r['n'] for r in drafts}
    back = (mine.filter(results_status='rejected')
            .values('subject__name', 'student__student_profile__class_group__name').annotate(note=Max('rejection_note'))[:5])
    return {
        'classes': [{'id': str(c.id), 'name': c.name, 'attendance_taken': c.id in taken,
                     'marks_not_sent': draft_by_class.get(c.id, 0)} for c in classes],
        'sent_back': [{'subject': r['subject__name'], 'class_name': r['student__student_profile__class_group__name'],
                       'note': r['note'] or ''} for r in back],
        'tests_published': Exam.objects.filter(school=school, status='published', subject__in=subjects_taught_by(user)).count(),
    }


def _bursar(user, school):
    from apps.fees.models import FeeInvoice, FeePayment
    owing = FeeInvoice.objects.filter(school=school).exclude(amount_due__lte=0)
    owing = [i for i in owing.only('student_id', 'amount_due', 'amount_paid') if i.amount_due > i.amount_paid]
    today = timezone.localdate()
    money = FeePayment.objects.filter(school=school, created_at__date=today)
    took = money.filter(kind='payment').aggregate(t=Sum('amount'))['t'] or Decimal('0')
    back = money.filter(kind='reversal').aggregate(t=Sum('amount'))['t'] or Decimal('0')
    return {
        'students_owing': len({i.student_id for i in owing}),
        'outstanding': float(sum((i.amount_due - i.amount_paid for i in owing), Decimal('0'))),
        'received_today': float(took - back),
    }


def _student(user, school):
    from apps.exams.models import Exam, ExamSession
    from apps.exams import cbt
    done = set(ExamSession.objects.filter(student=user, status='submitted').values_list('exam_id', flat=True))
    due = []
    for exam in Exam.objects.filter(school=school, status='published').exclude(pk__in=done).select_related('subject'):
        if cbt.student_may_sit(exam, user):
            due.append({'id': str(exam.id), 'title': exam.title, 'subject': exam.subject.name if exam.subject else None,
                        'open': bool(cbt.exam_is_open(exam)), 'ends': exam.end_time.isoformat() if exam.end_time else None})
    return {'exams_due': due[:10]}


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def home(request):
    user = request.user
    school = getattr(user, 'school', None)
    if school is None or user.role not in APPROVERS + ('teacher', 'bursary', 'student'):
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    body = {'role': user.role, 'term': school.current_term, 'academic_year': school.current_academic_year}
    if user.role in APPROVERS:
        body.update(_leaders(user, school))
    if user.role == 'teacher':
        body.update(_teacher(user, school))
    if user.role in ('bursary', 'school_admin', 'admin_officer'):
        body['fees'] = _bursar(user, school)
    if user.role == 'student':
        body.update(_student(user, school))
    return Response(body)
