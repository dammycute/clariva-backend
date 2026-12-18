"""CBT rules that touch the database: who may sit an exam, when an attempt ends, how it is
finalised, and how scores reach grades. Views stay thin and call these."""
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .marking import mark_answers
from .models import Exam, ExamSession, Question

# Extra seconds after an attempt's deadline for the last autosave to arrive before the
# server closes the attempt for the student.
CLOSE_GRACE_SECONDS = 60
# A manual Submit is still accepted this long after the deadline, but flagged as late.
LATE_GRACE_MINUTES = 5
# A student whose connection dropped keeps answering on their device. After the deadline the
# server waits this long for that device to come back online and hand in its answers.
# Past it the attempt is closed with whatever the server already has.
OFFLINE_GRACE_SECONDS = 600

CA_DEFAULT_MAX = 10
EXAM_DEFAULT_MAX = 70


# ── Who may sit an exam ──────────────────────────────────────────

def _student_class(student):
    profile = getattr(student, 'student_profile', None)
    return getattr(profile, 'class_group', None) if profile else None


def student_may_sit(exam: Exam, student) -> bool:
    """A student may sit an exam made for their class. An exam with no class chosen is open
    only to the year group of its subject, and to nobody if it has neither."""
    if exam.school_id != student.school_id:
        return False
    cls = _student_class(student)
    if cls is None:
        return False
    classes = list(exam.classes.all())          # uses the prefetched list when there is one
    if any(c.pk == cls.pk for c in classes):
        return True
    if classes:
        return False
    if exam.class_group_id:                      # older exams that only have the single class
        return exam.class_group_id == cls.pk
    subject = exam.subject
    return bool(subject and subject.year_group and cls.year_group == subject.year_group)


def exam_is_open(exam: Exam, now=None) -> bool:
    now = now or timezone.now()
    if exam.status != 'published':
        return False
    if exam.start_time and now < exam.start_time:
        return False
    if exam.end_time and now > exam.end_time:
        return False
    return True


# ── Time ─────────────────────────────────────────────────────────

def attempt_deadline(exam: Exam, started_at):
    """The server's own end time for one attempt."""
    candidates = []
    if exam.time_limit_enforced:
        candidates.append(started_at + timedelta(minutes=exam.duration_mins))
    if exam.end_time:
        candidates.append(exam.end_time)
    return min(candidates) if candidates else None


def seconds_left(session: ExamSession, now=None):
    now = now or timezone.now()
    if session.deadline is None:
        return None
    return max(0, int((session.deadline - now).total_seconds()))


def is_overdue(session: ExamSession, now=None) -> bool:
    now = now or timezone.now()
    return bool(session.deadline and now > session.deadline + timedelta(seconds=CLOSE_GRACE_SECONDS))


def is_expired(session: ExamSession, now=None) -> bool:
    """Past the deadline and past the wait for an offline device. Nothing more is accepted."""
    now = now or timezone.now()
    return bool(session.deadline and now > session.deadline + timedelta(seconds=OFFLINE_GRACE_SECONDS))


# ── Results visibility and grades ────────────────────────────────

def results_visible(exam: Exam) -> bool:
    if getattr(settings, 'HUB_MODE', False):
        return False                 # the exam hub has no answer keys: scores exist only in the cloud
    return exam.release_mode == 'immediate' or exam.results_released


def component_max(school, component: str, year_group=None, subject=None):
    """The maximum marks the school gave this component (CA 1, exam ...) for a year group, else the old defaults."""
    from apps.schools.grading import grading_for

    scale = grading_for(school.id, year_group, subject=subject)
    for c in scale.components or []:
        if c.get('key') == component and c.get('enabled', True) and c.get('max'):
            return Decimal(str(c['max']))
    return Decimal(EXAM_DEFAULT_MAX if component == 'exam' else CA_DEFAULT_MAX)


def refresh_part(school, student, subject, term, academic_year, component):
    """Work out one part of a student's grade (CA 1, Assignment, Exam ...) from every CBT that counts towards it.

    Each CBT is scaled to the part's maximum and the scaled scores are averaged, so a school can set any
    number of tests or assignments. A CBT the student did not sit is skipped, not counted as zero, and one
    whose scores are still held is not counted yet. An approved grade is never changed. With no CBT
    counting, the part is left as it is, so marks typed by hand are not wiped.
    """
    from apps.grades.models import Grade

    sessions = [s for s in ExamSession.objects.filter(
        student=student, status='submitted', total_marks__gt=0, exam__school=school, exam__subject=subject,
        exam__term=term or '', exam__academic_year=academic_year or '', exam__component=component,
    ).select_related('exam') if results_visible(s.exam)]
    if not sessions:
        return
    maximum = component_max(school, component, subject.year_group, subject=subject)
    average = sum(Decimal(s.score) / Decimal(s.total_marks) for s in sessions) / len(sessions)
    scaled = (average * maximum).quantize(Decimal('0.01'))

    grade, created = Grade.objects.get_or_create(
        school=school, student=student, subject=subject, term=term or '', academic_year=academic_year or '',
        defaults={component: scaled},
    )
    if not created and grade.results_status != 'approved':
        setattr(grade, component, scaled)
        grade.save()


def post_grade(session: ExamSession) -> None:
    """Write this attempt's score into the student's Grade (see refresh_part)."""
    exam = session.exam
    if not (exam.component and exam.subject_id and session.total_marks):
        return
    refresh_part(exam.school, session.student, exam.subject, exam.term, exam.academic_year, exam.component)


@transaction.atomic
def set_counts_towards(exam: Exam, component: str) -> int:
    """Change which part of the grade a CBT counts towards ('' = none) and rework the grades it touches.
    Returns how many students' grades were looked at."""
    old = exam.component
    exam.component = component or None
    exam.save(update_fields=['component'])
    sessions = list(ExamSession.objects.filter(exam=exam, status='submitted').select_related(
        'exam', 'exam__school', 'exam__subject', 'student'))
    for s in sessions:
        for part in {old, component}:
            if part and exam.subject_id:
                refresh_part(exam.school, s.student, exam.subject, exam.term, exam.academic_year, part)
    return len(sessions)


# ── Finishing an attempt ─────────────────────────────────────────

@transaction.atomic
def finalize_session(session_id, answers=None, reason='student', now=None, finished_in_time=False):
    """Mark and close one attempt. Safe to call twice: the second call changes nothing.

    reason: 'student' (they pressed Submit), 'time' (the deadline passed) or 'closed'
    (the exam was closed). `finished_in_time` is the student's device saying it finished before
    the clock ran out while offline; it is believed only inside the offline wait.
    Returns (session, did_finalize).
    """
    now = now or timezone.now()
    session = (ExamSession.objects.select_for_update(of=('self',))   # lock only this row: Postgres cannot lock the nullable side of a join
               .select_related('exam', 'exam__school', 'exam__subject', 'student')
               .get(pk=session_id))
    if session.status != 'active':
        return session, False

    exam = session.exam
    saved = {str(a.question_id): a.answer for a in session.saved_answers.all()}
    merged = {**saved, **{str(k): v for k, v in (answers or {}).items()}}

    if getattr(settings, 'HUB_MODE', False):
        score = total = None         # no answer keys on the hub: the cloud marks these answers at sync
    else:
        score, total = mark_answers(list(Question.objects.filter(exam=exam)), merged)

    late = False
    if reason == 'student' and session.deadline:
        late = now > session.deadline + timedelta(minutes=LATE_GRACE_MINUTES)
        if finished_in_time and not is_expired(session, now):
            late = False

    session.answers = merged
    session.score = score
    session.total_marks = total
    session.passed = ((score / total * 100) >= exam.pass_mark if total else False) if score is not None else None
    session.submitted_at = now
    session.status = 'submitted'
    session.late_submission = late
    session.auto_submitted = reason != 'student'
    session.save()

    if results_visible(exam):
        post_grade(session)
    return session, True


def close_overdue_sessions(**filters) -> int:
    """Submit every running attempt whose deadline has passed. Called whenever an attempt or
    its exam is touched, so no background job is needed."""
    now = timezone.now()
    cutoff = now - timedelta(seconds=OFFLINE_GRACE_SECONDS)
    ids = list(ExamSession.objects.filter(status='active', deadline__lt=cutoff, **filters)
               .values_list('id', flat=True))
    closed = 0
    for sid in ids:
        _, did = finalize_session(sid, reason='time', now=now)
        closed += int(did)
    return closed


def close_exam(exam: Exam) -> int:
    """Close the exam and submit every unfinished attempt. Returns how many were submitted."""
    exam.status = 'closed'
    exam.closed_at = timezone.now()
    exam.save(update_fields=['status', 'closed_at'])
    closed = 0
    for sid in list(ExamSession.objects.filter(exam=exam, status='active').values_list('id', flat=True)):
        _, did = finalize_session(sid, reason='closed')
        closed += int(did)
    return closed


@transaction.atomic
def release_results(exam: Exam) -> int:
    """Let students see their scores and write the grades. Returns how many grades were posted."""
    exam.results_released = True
    exam.results_released_at = timezone.now()
    exam.save(update_fields=['results_released', 'results_released_at'])
    posted = 0
    for session in ExamSession.objects.filter(exam=exam, status='submitted').select_related(
            'exam', 'exam__school', 'exam__subject', 'student'):
        post_grade(session)
        posted += 1
    return posted


# ── JAMB mock scores ─────────────────────────────────────────────

def section_scores(session: ExamSession):
    """For a JAMB mock: each subject scored out of 100, in the order the subjects first appear.

    Returns (rows, total, out_of); four subjects give a total out of 400, like the real UTME."""
    from .marking import is_correct

    answers = session.answers or {}
    per = {}
    for q in Question.objects.filter(exam=session.exam).order_by('order', 'created_at'):
        row = per.setdefault(q.section or 'Other', [0, 0])
        row[1] += q.mark
        if is_correct(q, answers.get(str(q.id))):
            row[0] += q.mark
    rows = [{'section': name, 'right': right, 'total': total, 'score': round(100 * right / total) if total else 0}
            for name, (right, total) in per.items()]
    return rows, sum(r['score'] for r in rows), 100 * len(rows)
