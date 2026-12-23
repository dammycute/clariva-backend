"""Hub side: the invigilator screen.

The exam teacher types their code on the hub (the same code that opens the exam). That gives the browser a
signed pass for that one exam, good for 12 hours. With it the screen lists who has signed in, who is writing,
how far each student is and who has submitted (never a score), and can free a student's account from a device
that died, so they can carry on from another one.
"""
from django.core import signing
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

PASS_SALT = 'clarriva-hub-invigilator'
PASS_HOURS = 12


def make_pass(exam_id) -> str:
    return signing.dumps({'exam': str(exam_id)}, salt=PASS_SALT)


def pass_exam(token) -> str | None:
    """The exam id a pass is for, or None when it is missing, forged or older than 12 hours."""
    try:
        return signing.loads(token or '', salt=PASS_SALT, max_age=PASS_HOURS * 3600)['exam']
    except (signing.BadSignature, KeyError, TypeError):
        return None


def exam_list():
    """Every exam pack on this hub, for the screen's first page. Nothing secret: titles, times and holders."""
    from .local import current_packs
    return [{
        'exam_id': str(p.exam_id), 'title': p.title, 'start_time': p.start_time, 'end_time': p.end_time,
        'duration_mins': p.duration_mins, 'open': bool(p.unlocked_at), 'has_codes': bool(p.unlock_wrapped),
        'teacher': p.officer_name,
    } for p in current_packs().order_by('start_time', 'title')]


def room(exam_id, now=None):
    """Where every student of the exam is. No scores: the hub has none."""
    from apps.accounts.models import User
    from apps.exams.models import Exam, ExamSession, Question
    from apps.students.models import StudentProfile
    from .local import current_packs
    from .models import HubPin

    now = now or timezone.now()
    pack = current_packs().get(exam_id=exam_id)
    closed = Exam.objects.filter(pk=exam_id, status='closed').exists()
    ids = list(HubPin.objects.filter(exam_id=exam_id).values_list('student_id', flat=True))
    users = {u.pk: u for u in User.objects.filter(pk__in=ids)}
    profiles = {p.user_id: p for p in StudentProfile.objects.filter(user_id__in=ids).select_related('class_group')}
    sessions = {s.student_id: s for s in ExamSession.objects.filter(exam_id=exam_id, student_id__in=ids).annotate(
        answered=Count('saved_answers', filter=~Q(saved_answers__answer='')))}
    total = Question.objects.filter(exam_id=exam_id).count()

    rows = []
    for pk in ids:
        user, profile, session = users.get(pk), profiles.get(pk), sessions.get(pk)
        if user is None:
            continue
        if session and session.submitted_at:
            state = 'submitted'
        elif session and session.status == 'active':
            state = 'writing'
        elif user.session_device:
            state = 'signed_in'
        else:
            state = 'waiting'
        left = None
        if state == 'writing' and session.deadline:
            left = max(0, int((session.deadline - now).total_seconds()))
        rows.append({
            'student_id': str(pk), 'name': user.get_full_name() or user.username,
            'admission_no': getattr(profile, 'admission_no', '') or '',
            'class': profile.class_group.name if profile and profile.class_group else '',
            'state': state, 'device': user.session_device or '',
            'answered': session.answered if session else 0, 'total': total, 'seconds_left': left,
            'left_window': session.tab_switches if session else 0,
            'late': bool(session and session.late_submission), 'auto_submitted': bool(session and session.auto_submitted),
            'last_saved_at': session.last_saved_at if session else None,
        })
    order = {'writing': 0, 'signed_in': 1, 'waiting': 2, 'submitted': 3}
    rows.sort(key=lambda r: (order[r['state']], r['class'], r['name']))
    counts = {state: sum(r['state'] == state for r in rows) for state in order}
    return {
        'exam_id': str(exam_id), 'title': pack.title, 'start_time': pack.start_time, 'end_time': pack.end_time,
        'duration_mins': pack.duration_mins, 'teacher': pack.officer_name,
        'counts': counts, 'students': rows, 'now': now, 'closed': closed,
    }


def free_device(exam_id, student_id) -> bool:
    """Sign a student of this exam out of every device, so they can sign in again on another one.
    Their attempt and saved answers are kept; the clock keeps running. False when they are not in this exam."""
    from apps.accounts.models import User
    from apps.accounts.sessions import end_session
    from .models import HubPin

    if not HubPin.objects.filter(exam_id=exam_id, student_id=student_id).exists():
        return False
    user = User.objects.filter(pk=student_id).first()
    if user is None:
        return False
    end_session(user)
    from .chain import record
    record('device_freed', exam_id=exam_id, student_id=user.pk)
    return True


def give_new_pin(exam_id, student_id):
    """A new PIN for a student of this exam who forgot their password or lost their slip, made on the hub so it works with no internet.
    It replaces the lost one on every exam that used it (the whole term). The old PIN stops working; the student's attempt and answers are kept. Returns the PIN (shown once), or None
    when the student is not in this exam. Clarriva sees it in the hub's record."""
    from apps.accounts.hashing import hash_generated
    from apps.exams.models import Exam
    from .chain import record
    from .local import no_pin_key
    from .models import HubPin, HubPinReplaced
    from .pins import new_pin

    row = HubPin.objects.filter(exam_id=exam_id, student_id=student_id).first()
    if row is None:
        return None
    pin = new_pin()
    lost, hashed = row.pin_hash, hash_generated(pin)
    with transaction.atomic():
        rows = HubPin.objects.filter(student_id=row.student_id, pin_hash=lost)
        if not lost:                      # they never had a PIN: it covers this term's exams only
            exam = Exam.objects.get(pk=exam_id)
            same_term = Exam.objects.filter(term=exam.term, academic_year=exam.academic_year)
            rows = rows.filter(exam_id__in=list(same_term.values_list('pk', flat=True)))
            lost = no_pin_key({'term': exam.term, 'academic_year': exam.academic_year})
        rows.update(pin_hash=hashed)
        HubPinReplaced.objects.filter(student_id=row.student_id, new_hash=lost).update(new_hash=hashed)
        HubPinReplaced.objects.update_or_create(student_id=row.student_id, old_hash=lost,
                                                defaults={'new_hash': hashed})
    record('new_pin', exam_id=exam_id, student_id=student_id)
    return pin
