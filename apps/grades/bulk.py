"""Save many students' marks for one subject and term in a single request.

All or nothing: if any row is refused, no row is saved, and every refused row is named.
Each row goes through ``GradeSerializer``, so who may write, mark limits, the approval lock
and the same-school rule are the ones a single save uses.
"""
import uuid

from django.db import IntegrityError, transaction
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.exams.models import StudentSubject, Subject
from .models import MARKS, Grade

MAX_ROWS = 500


class SavedAtTheSameTime(APIException):
    status_code = 409
    default_detail = 'Someone else saved these marks at the same moment. Reload and try again.'


class _RowsRefused(Exception):
    def __init__(self, rows):
        self.rows = rows


def _text(detail):
    """The first readable sentence in a DRF error."""
    if isinstance(detail, dict):
        key, value = next(iter(detail.items()))
        message = _text(value)
        if 'Invalid pk' in message or 'valid UUID' in message:
            return f'Unknown {key}.'
        return message
    if isinstance(detail, (list, tuple)):
        return _text(detail[0])
    return str(detail)


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _read_request(data):
    subject_id, term, year = (data.get(k) for k in ('subject', 'term', 'academic_year'))
    rows = data.get('rows')
    if not (_uuid(subject_id) and isinstance(term, str) and term and isinstance(year, str) and year):
        raise ValidationError({'detail': 'subject, term and academic_year are required.'})
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ROWS:
        raise ValidationError({'detail': f'Send between 1 and {MAX_ROWS} rows.'})
    by_student = {}
    for row in rows:
        student = _uuid(row.get('student')) if isinstance(row, dict) else None
        if student is None or set(row) - {'student', *MARKS}:
            raise ValidationError({'detail': 'Each row needs a student and may only hold ca1, ca2, assignment and exam.'})
        if student in by_student:
            raise ValidationError({'detail': 'A student appears twice.'})
        by_student[student] = {k: row[k] for k in MARKS if k in row}
    return _uuid(subject_id), term, year, by_student


def save_class_marks(view, data):
    """Returns ``(counts, refused_rows)``; when ``refused_rows`` is set nothing was saved."""
    subject_id, term, year, rows = _read_request(data)
    user = view.request.user
    if user.school_id and not Subject.objects.filter(pk=subject_id, school_id=user.school_id).exists():
        raise ValidationError({'detail': 'That subject is not part of your school.'})

    try:
        with transaction.atomic():
            # Locked so a row cannot be approved between the check below and the write.
            locked = Grade.objects.select_for_update().filter(
                subject_id=subject_id, term=term, academic_year=year, student_id__in=rows)
            if user.school_id:
                locked = locked.filter(school_id=user.school_id)
            existing = {g.student_id: g for g in locked}

            to_save, refused = [], {}
            counts = {'created': 0, 'updated': 0, 'unchanged': 0, 'skipped': 0}
            for student_id, marks in rows.items():
                grade = existing.get(student_id)
                if grade is None and all(v in (None, '') for v in marks.values()):
                    counts['skipped'] += 1
                    continue
                sent = {'student': str(student_id), 'subject': str(subject_id),
                        'term': term, 'academic_year': year, **marks}
                serializer = view.get_serializer(grade, data=sent, partial=grade is not None)
                try:
                    serializer.is_valid(raise_exception=True)
                except (ValidationError, PermissionDenied) as error:
                    refused[str(student_id)] = _text(error.detail)
                    continue
                if grade is not None and all(
                    serializer.validated_data[k] == getattr(grade, k)
                    for k in marks if k in serializer.validated_data
                ):
                    counts['unchanged'] += 1
                    continue
                counts['updated' if grade else 'created'] += 1
                to_save.append(serializer)

            if refused:
                raise _RowsRefused(refused)

            for serializer in to_save:
                if serializer.instance is None:
                    serializer.save(school=serializer.validated_data['student'].school)
                else:
                    serializer.save()
                # A student with a mark in a subject is on that subject's list.
                saved = serializer.instance
                if not StudentSubject.objects.filter(student_id=saved.student_id, subject_id=subject_id).exists():
                    StudentSubject.objects.create(
                        school_id=saved.school_id, student_id=saved.student_id,
                        subject_id=subject_id, academic_year=year,
                    )
    except _RowsRefused as error:
        return None, error.rows
    except IntegrityError:
        raise SavedAtTheSameTime()
    return counts, None
