"""Cloud side: take the attempts a hub sends, mark them and keep them like online attempts.

Each attempt is checked on its own: this hub's school, an exam sat on the hub, a student who was expected
to sit it, the exam's own questions. Clarriva marks it with its current answer keys (the hub has none), keeps the
hub's times and flags, and writes the report-card part when the exam's results are released, exactly as for an
online attempt.

The hub's attempt id is the key. The same copy again is fine ("already_there"); a different copy of an attempt
already received is refused and noted, so a result can never be swapped after it arrived.
"""
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.exams.models import Exam, ExamAnswer, ExamSession, Question

from .models import ExamPin, HubResult
from .pins import term_pins

MAX_ANSWER = 5000

# Refusals that nothing can ever change: Clarriva already holds an attempt and keeps the first one. The hub settles
# these. Every other refusal is something the school can put right (a missing slip, a damaged copy), so the hub keeps
# the result waiting and sends it again at the next sync.
DIFFERENT_COPY = 'Clarriva already has a different copy of this attempt. The first one is kept.'
ALREADY_ATTEMPTED = 'The student already has an attempt for this exam in Clarriva. That one is kept.'
FINAL_REFUSALS = (DIFFERENT_COPY, ALREADY_ATTEMPTED)


def _when(value):
    return parse_datetime(value) if isinstance(value, str) and value else None


def _refuse(reason):
    return 'refused', reason


def was_expected(exam, student_id) -> bool:
    """This student could have sat this exam on a hub: they were given a login slip, or they are one of its
    students (who sign in with their own password)."""
    from apps.accounts.models import User
    from apps.exams.cbt import student_may_sit
    if (term_pins(exam).filter(student_id=student_id).exists()
            or ExamPin.objects.filter(exam=exam, student_id=student_id).exists()):
        return True
    student = (User.objects.filter(pk=student_id, school_id=exam.school_id, role='student')
               .select_related('student_profile').first())
    return bool(student and getattr(student, 'student_profile', None) and student_may_sit(exam, student))


def receive_one(hub_school_id, hub, record, via='sync'):
    """Returns (outcome, reason). outcome: 'saved', 'already_there' or 'refused'."""
    from apps.exams import cbt
    from apps.exams.marking import mark_answers
    from .outbox import content_hash

    try:
        session_id, exam_id, student_id = record['session_id'], record['exam_id'], record['student_id']
        answers = record.get('answers') or {}
        if not isinstance(answers, dict):
            return _refuse('The answers were not readable.')
    except (KeyError, TypeError):
        return _refuse('The attempt was not readable.')
    if content_hash(record) != record.get('content_hash'):
        return _refuse('The attempt was damaged on the way. It will be sent again.')

    earlier = HubResult.objects.filter(session_id=session_id).first()
    if earlier:
        if earlier.content_hash == record['content_hash']:
            return 'already_there', ''
        if not earlier.problem:
            earlier.problem = 'A different copy of this attempt arrived later and was not used.'
            earlier.save(update_fields=['problem'])
        return _refuse(DIFFERENT_COPY)

    exam = Exam.objects.filter(pk=exam_id, school_id=hub_school_id).select_related('school', 'subject').first()
    if exam is None:
        return _refuse('This exam is not one of this school’s exams.')
    if not was_expected(exam, student_id):
        return _refuse('This student is not on the list for this exam.')
    if ExamSession.objects.filter(exam=exam, student_id=student_id).exclude(pk=session_id).exists():
        HubResult.objects.create(session_id=session_id, hub=hub, school_id=hub_school_id, exam=exam,
                                 student_id=student_id, content_hash=record['content_hash'], via=via,
                                 pack_version=record.get('pack_version'),
                                 problem='The student already had an attempt in Clarriva; that one is kept.')
        return _refuse(ALREADY_ATTEMPTED)

    questions = list(Question.objects.filter(exam=exam))
    known = {str(q.id) for q in questions}
    answers = {str(k): str(v)[:MAX_ANSWER] for k, v in answers.items() if str(k) in known}
    score, total = mark_answers(questions, answers)
    submitted = _when(record.get('submitted_at')) or timezone.now()
    try:
        with transaction.atomic():
            session = ExamSession.objects.create(
                pk=session_id, school=exam.school, exam=exam, student_id=student_id,
                started_at=_when(record.get('started_at')), submitted_at=submitted,
                deadline=_when(record.get('deadline')), answers=answers,
                question_order=record.get('question_order'), tab_switches=int(record.get('tab_switches') or 0),
                late_submission=bool(record.get('late_submission')),
                auto_submitted=bool(record.get('auto_submitted')), status='submitted', score=score,
                total_marks=total, passed=(score / total * 100) >= exam.pass_mark if total else False,
                device_info={'via': 'hub', 'hub': hub.name if hub else ''},
            )
            ExamAnswer.objects.bulk_create([ExamAnswer(session=session, question_id=qid, answer=text)
                                            for qid, text in answers.items()])
            HubResult.objects.create(session_id=session_id, hub=hub, school_id=hub_school_id, exam=exam,
                                     student_id=student_id, content_hash=record['content_hash'], via=via,
                                     pack_version=record.get('pack_version'))
    except IntegrityError:          # the same attempt arrived twice at once: the other request saved it
        return 'already_there', ''
    if cbt.results_visible(exam):
        cbt.post_grade(session)
    return 'saved', ''


def receive(hub, records, via='sync'):
    """[{session_id, outcome, reason}] for each attempt, in order."""
    replies = []
    for record in records:
        outcome, reason = receive_one(hub.school_id, hub, record if isinstance(record, dict) else {}, via=via)
        replies.append({'session_id': str((record or {}).get('session_id', '')) if isinstance(record, dict) else '',
                        'outcome': outcome, 'reason': reason})
    return replies
