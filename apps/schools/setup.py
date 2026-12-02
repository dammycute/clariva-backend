"""The setup checklist for one school, worked out from its real records (plan 4.1). Counts only."""
from django.db.models import Q

from apps.accounts.models import User
from apps.classes.models import Class, Level
from apps.exams.models import Subject
from apps.fees.models import FeeItem
from apps.students.models import StudentProfile
from .models import GradingConfig, SectionGrading


def setup_steps(school):
    """The ten steps with whether each is done and a short detail."""
    marks = school.setup_marks or {}
    on = list(Level.objects.filter(school=school, is_active=True).order_by('order').values_list('name', flat=True))
    classes = Class.objects.filter(school=school).count()
    subjects = Subject.objects.filter(school=school, year_group__in=on)
    total_subjects = subjects.count()
    with_teacher = subjects.filter(Q(teacher__isnull=False) | Q(teaching_assignments__isnull=False)).distinct().count()
    staff = User.objects.filter(school=school).exclude(role__in=('student', 'parent', 'school_admin')).count()
    students = StudentProfile.objects.filter(school=school).count()
    fee_items = FeeItem.objects.filter(school=school).count()
    grading = (GradingConfig.objects.filter(school=school).exists()
               or SectionGrading.objects.filter(school=school).exists() or bool(marks.get('grading')))

    def plural(n, one, many):
        return f'{n} {one if n == 1 else many}'

    now = f'{school.current_term} {school.current_academic_year}'
    steps = [
        {'id': 1, 'done': bool(marks.get('year_term')), 'detail': now if marks.get('year_term') else f'Now set to {now}'},
        {'id': 2, 'done': bool(on), 'detail': f'{len(on)} levels on ({on[0]} to {on[-1]})' if on else 'No level is switched on'},
        {'id': 3, 'done': classes > 0, 'detail': plural(classes, 'class', 'classes')},
        {'id': 4, 'done': total_subjects > 0, 'detail': plural(total_subjects, 'subject', 'subjects')},
        {'id': 5, 'done': grading, 'detail': 'Saved' if grading else 'The standard scales are in use'},
        {'id': 6, 'done': staff > 0, 'detail': plural(staff, 'staff member', 'staff members')},
        {'id': 7, 'done': with_teacher > 0,
         'detail': f'{with_teacher} of {total_subjects} subjects {"has" if with_teacher == 1 else "have"} a teacher'},
        {'id': 8, 'done': students > 0, 'detail': plural(students, 'student', 'students')},
        {'id': 9, 'done': bool(marks.get('handout')), 'detail': 'Handed out' if marks.get('handout') else 'Not yet'},
        {'id': 10, 'done': fee_items > 0, 'detail': plural(fee_items, 'fee', 'fees')},
    ]
    return steps
