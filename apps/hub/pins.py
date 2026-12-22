"""Exam PINs and offline batches (cloud side).

Each student gets one 6-digit PIN for all the hub exams of a term. It is printed on an exam slip once; only a hash
is kept, and that hash travels inside each locked pack so the hub can check the PIN with no internet.
"""
import secrets

from django.db import transaction
from django.db.models import Exists, OuterRef, Value
from django.db.models.functions import Coalesce

from apps.accounts.hashing import hash_many

from .models import OfflineBatch, TermPin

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


def term_of(exam):
    """What one PIN covers: (term, academic year)."""
    return batch_of(exam)[:2]


def term_pins(exam):
    """The PINs that work for this exam: its school's, for its term."""
    term, year = term_of(exam)
    return TermPin.objects.filter(school_id=exam.school_id, term=term, academic_year=year)


@transaction.atomic
def make_pins(exam, students, replace=False):
    """This term's PINs for these students. Returns [(student, pin)] for the PINs made now; a student who already
    has one keeps it unless `replace`. Old PINs stop working once replaced."""
    term, year = term_of(exam)
    have = set(term_pins(exam).values_list('student_id', flat=True))
    todo = [s for s in students if replace or s.pk not in have]
    pins = [new_pin() for _ in todo]
    for student, hashed in zip(todo, hash_many(pins)):
        TermPin.objects.update_or_create(school_id=exam.school_id, student=student, term=term, academic_year=year,
                                         defaults={'pin_hash': hashed})
    return list(zip(todo, pins))
