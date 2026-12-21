"""Hub side: what the exam teacher can do to a running exam from the invigilator screen.

Extend time: more minutes for the whole room or for one student who is writing now. 1 to 15 minutes a time, a
reason is needed, and every extension is written to the tamper log (Clarriva sees it on the next sync).
Close exam: every attempt still open is submitted with the answers saved so far, nobody can start, and the codes
do not open it again. Only Clarriva (an admin) can reopen an exam.
"""
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

MAX_EXTEND_MINUTES = 15
REASON_LENGTH = 300


class RoomToolError(Exception):
    """`code` is how the screen tells the cases apart; `status` is the HTTP answer."""

    def __init__(self, message, status=400, code=''):
        super().__init__(message)
        self.status, self.code = status, code


def _minutes(value) -> int:
    # bool is a kind of int in Python, so True would otherwise pass as "1 minute".
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_EXTEND_MINUTES:
        raise RoomToolError(f'Give a whole number of minutes from 1 to {MAX_EXTEND_MINUTES}.', code='minutes')
    return value


def _reason(value) -> str:
    text = value.strip() if isinstance(value, str) else ''
    if not text:
        raise RoomToolError('Say why more time is needed. It is kept in the exam record.', code='reason')
    return text[:REASON_LENGTH]


def _student(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise RoomToolError('That student is not in this exam.', status=404, code='no_student')


def extend_time(exam_id, minutes, reason, student=None, now=None) -> dict:
    """Give more time to the whole room (student=None) or to one student who is writing now."""
    from apps.exams.models import Exam, ExamSession

    from .chain import record
    from .models import HubPack, HubPin

    minutes, reason = _minutes(minutes), _reason(reason)
    student_id = _student(student) if student not in (None, '') else None
    now = now or timezone.now()
    more = timedelta(minutes=minutes)
    with transaction.atomic():
        exam = Exam.objects.select_for_update().get(pk=exam_id)
        if exam.status == 'closed':
            raise RoomToolError('This exam is closed, so it cannot be given more time.', status=409, code='closed')
        sessions = ExamSession.objects.select_for_update().filter(exam=exam, status='active', deadline__isnull=False)
        if student_id:
            if not HubPin.objects.filter(exam_id=exam_id, student_id=student_id).exists():
                raise RoomToolError('That student is not in this exam.', status=404, code='no_student')
            sessions = sessions.filter(student_id=student_id)
            if not sessions:
                raise RoomToolError('That student is not writing now, so there is no time to add.', status=409,
                                    code='not_writing')
        changed = 0
        for session in sessions:
            # Time that ran out a moment ago (the attempt not yet closed) counts from now, not from the old end.
            session.deadline = max(session.deadline, now) + more
            session.save(update_fields=['deadline'])
            changed += 1
        if student_id is None and exam.end_time:
            # The room's window moves too, so a student who has not started yet still gets their full time.
            exam.end_time = max(exam.end_time, now) + more
            exam.save(update_fields=['end_time'])
            HubPack.objects.filter(exam_id=exam_id).update(end_time=exam.end_time)
    record('time_extended', exam_id=exam_id, student_id=student_id, minutes=minutes, reason=reason,
           whole_room=student_id is None, students=changed)
    return {'extended': True, 'minutes': minutes, 'whole_room': student_id is None, 'students': changed}


def close_exam(exam_id) -> dict:
    """Close the exam now. Safe to call again: the second call changes and logs nothing."""
    from apps.exams import cbt
    from apps.exams.models import Exam

    from .chain import record
    with transaction.atomic():
        exam = Exam.objects.select_for_update().get(pk=exam_id)
        if exam.status == 'closed':
            return {'closed': True, 'submitted': 0}
        submitted = cbt.close_exam(exam)
    record('exam_closed', exam_id=exam_id, submitted=submitted)
    return {'closed': True, 'submitted': submitted}
