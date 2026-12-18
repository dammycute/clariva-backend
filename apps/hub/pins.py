"""Exam PINs and offline batches (cloud side).

Each student gets a new 6-digit PIN for each exam sat on the hub. It is printed on an exam slip once; only a hash
is kept, and that hash travels inside the locked pack so the hub can check the PIN with no internet.
"""
import secrets

from django.db import transaction
from django.db.models import Exists, OuterRef, Value
from django.db.models.functions import Coalesce

from apps.accounts.hashing import hash_many

from .models import ExamPin, OfflineBatch

PIN_DIGITS = 6


def new_pin() -> str:
    return f'{secrets.randbelow(10 ** PIN_DIGITS):0{PIN_DIGITS}d}'


def batch_of(exam):
    """The batch an exam belongs to: (term, academic year, part)."""
    return exam.term or '', exam.academic_year or '', exam.component or ''


def is_offline(exam) -> bool:
    term, year, component = batch_of(exam)
    return OfflineBatch.objects.filter(school_id=exam.school_id, term=term, academic_year=year,
                                       component=component).exists()


def offline_filter(queryset):
    """Only the exams of a queryset that are in one of their school's offline batches."""
    queryset = queryset.annotate(_term=Coalesce('term', Value('')), _year=Coalesce('academic_year', Value('')),
                                 _part=Coalesce('component', Value('')))
    batch = OfflineBatch.objects.filter(school_id=OuterRef('school_id'), term=OuterRef('_term'),
                                        academic_year=OuterRef('_year'), component=OuterRef('_part'))
    return queryset.filter(Exists(batch))


@transaction.atomic
def make_pins(exam, students, replace=False):
    """PINs for these students on this exam. Returns [(student, pin)] for the PINs made now; a student who already
    has one keeps it unless `replace`. Old PINs stop working once replaced."""
    have = set(ExamPin.objects.filter(exam=exam).values_list('student_id', flat=True))
    todo = [s for s in students if replace or s.pk not in have]
    pins = [new_pin() for _ in todo]
    for student, hashed in zip(todo, hash_many(pins)):
        ExamPin.objects.update_or_create(exam=exam, student=student,
                                         defaults={'school_id': exam.school_id, 'pin_hash': hashed})
    return list(zip(todo, pins))
