"""Who teaches what: the one place that answers it (plan S5).

`Subject.teacher` is the default teacher for every class of the subject's year group. A
`TeachingAssignment` gives one class its own teacher; once a class has one for a subject,
only the teachers listed there teach it. A form teacher also works with their own class
(marks for any subject, attendance). Every list and rule that depends on "my subjects" or
"my classes" asks here, so they cannot disagree.
"""
from django.db.models import Exists, OuterRef, Q

from apps.classes.models import Class, TeachingAssignment


def teaches(user, subject, class_obj=None):
    """May this teacher mark this subject, for one class (or, with no class, for any class)?"""
    if subject is None or getattr(user, 'id', None) is None:
        return False
    if class_obj is None:
        return (subject.teacher_id == user.id
                or TeachingAssignment.objects.filter(teacher=user, subject=subject).exists())
    rows = TeachingAssignment.objects.filter(subject=subject, class_group=class_obj)
    if rows.exists():
        return rows.filter(teacher=user).exists()
    return subject.teacher_id == user.id


def subjects_taught_by(user):
    """Subjects of the teacher's school that they teach in at least one class."""
    from apps.exams.models import Subject
    return (Subject.objects.filter(school_id=user.school_id)
            .filter(Q(teacher=user) | Q(teaching_assignments__teacher=user)).distinct())


def classes_taught_by(user):
    """Classes the teacher has: their form classes, classes they were given, and classes where
    they are the subject's default teacher and nobody else was given the class."""
    from apps.exams.models import Subject
    overridden = TeachingAssignment.objects.filter(
        subject_id=OuterRef('pk'), class_group_id=OuterRef(OuterRef('pk')))
    default_for_class = Subject.objects.filter(
        school_id=user.school_id, teacher=user, year_group=OuterRef('year_group'),
    ).exclude(Exists(overridden))
    return (Class.objects.filter(school_id=user.school_id)
            .filter(Q(form_teacher=user) | Q(teaching_assignments__teacher=user) | Q(Exists(default_for_class)))
            .distinct())


def marks_visible_to(user):
    """A Q for Grade rows this teacher may see: the classes and subjects they teach, and every
    subject for the students of their own form class."""
    cls = 'student__student_profile__class_group_id'
    anyone = TeachingAssignment.objects.filter(
        subject_id=OuterRef('subject_id'), class_group_id=OuterRef(cls))
    mine = anyone.filter(teacher=user)
    return (Q(Exists(mine))
            | (Q(subject__teacher=user) & ~Q(Exists(anyone)))
            | Q(student__student_profile__class_group__form_teacher=user))
