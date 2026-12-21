"""Warnings for an exam sat on an exam hub, for the school admin. Cloud side.

Worked out each time they are asked for, from what the hubs sent. They warn only: they never block or change a
result. Each says plainly what was seen, so the school can look into it.
"""
from collections import Counter
from itertools import combinations

CLOCK_OFF_SECONDS = 120          # same limit as the hub_sync warning
LATE_GRACE_SECONDS = 60
SIMILAR_SHARE = 0.9              # share of answered questions with the same answer
SIMILAR_MIN_SAME = 3
FREES_TO_FLAG = 2


def _name(user):
    return user.get_full_name() or user.username


def _minutes(seconds):
    m = round(abs(seconds) / 60)
    return f'{m} minute{"s" if m != 1 else ""}' if m else f'{abs(seconds)} seconds'


MAX_LISTED = 10                  # entries named in one warning
REASON_SHOWN = 120               # letters of a reason shown (the hub's text is not trusted to be short)


def closes_and_reopens(exam):
    """(closes the hubs reported, reopens an admin asked for) for this exam."""
    from .models import HubExamReopen, HubLogReceived
    # Only hubs of the exam's own school: a log entry names an exam by number, and any hub can write any number.
    return (HubLogReceived.objects.filter(exam_id=exam.pk, kind='exam_closed', hub__school_id=exam.school_id).count(),
            HubExamReopen.objects.filter(exam_id=exam.pk).count())


def _hub_changes(exam, flags):
    """Warnings for what the exam teacher did on the hub that changes what students were allowed: more time, and a
    close with students still writing."""
    from apps.accounts.models import User
    from .models import HubLogReceived

    log = HubLogReceived.objects.filter(exam_id=exam.pk, kind__in=('time_extended', 'exam_closed'),
                                        hub__school_id=exam.school_id).order_by('at')
    extended = [e for e in log if e.kind == 'time_extended']
    if extended:
        ids = {e.student_id for e in extended if e.student_id}
        names = {u.pk: _name(u) for u in User.objects.filter(pk__in=ids, school_id=exam.school_id)}
        lines = []
        for e in extended[:MAX_LISTED]:
            minutes = e.detail.get('minutes')
            who = 'everyone' if e.detail.get('whole_room') else names.get(e.student_id, 'a student')
            reason = str(e.detail.get('reason') or '')[:REASON_SHOWN]
            lines.append(f'{minutes} minutes for {who} ({reason})')
        more = f' and {len(extended) - MAX_LISTED} more' if len(extended) > MAX_LISTED else ''
        flags.append({'kind': 'time_extended', 'text': (
            'More time was given on the hub: ' + '; '.join(lines) + more + '. Check each reason is fair.')})
    closes, reopens = closes_and_reopens(exam)
    handed_in = sum(int(e.detail.get('submitted') or 0) for e in log if e.kind == 'exam_closed')
    if handed_in:
        text = (f'The exam was closed on the hub while {handed_in} {"student was" if handed_in == 1 else "students were"} '
                'still writing. Their attempts were handed in as they stood.')
        can = closes > reopens
        text += (' You can reopen it for students who have not been handed in.' if can
                 else ' A reopen was asked for; the hub opens it again at its next sync.' if reopens else '')
        flags.append({'kind': 'closed_early', 'text': text, 'can_reopen': can})


def exam_flags(exam) -> list:
    """[{kind, text}] for this exam, most serious first."""
    from apps.accounts.models import User
    from apps.exams.marking import is_correct, normalise
    from apps.exams.models import ExamAnswer, ExamSession, Question
    from .models import Hub, HubLogReceived, HubResult

    flags = []
    hub_ids = set(HubResult.objects.filter(exam=exam).values_list('hub_id', flat=True))
    hub_ids |= set(HubLogReceived.objects.filter(exam_id=exam.pk).values_list('hub_id', flat=True))
    hubs = list(Hub.objects.filter(pk__in=hub_ids - {None}, school_id=exam.school_id).order_by('name'))

    # The tamper record does not join up.
    for hub in hubs:
        bad = Counter(HubLogReceived.objects.filter(hub=hub, joins=False).values_list('problem', flat=True))
        if bad:
            parts = []
            if bad.get('changed'):
                parts.append(f'{bad["changed"]} entr{"ies" if bad["changed"] != 1 else "y"} changed')
            if bad.get('rewritten'):
                parts.append(f'{bad["rewritten"]} entr{"ies" if bad["rewritten"] != 1 else "y"} different from '
                             'what Clarriva had before')
            if bad.get('gap'):
                parts.append(f'{bad["gap"]} after a missing part')
            flags.append({'kind': 'record_broken', 'text': (
                f'The record kept on “{hub.name}” does not join up ({", ".join(parts)}). Something on that laptop '
                'may have been changed. Ask who had the laptop, and check these results.')})

    # The hub's clock was off at its last sync.
    for hub in hubs:
        skew = hub.clock_skew_seconds
        if skew is not None and abs(skew) > CLOCK_OFF_SECONDS:
            way = 'ahead' if skew > 0 else 'behind'
            flags.append({'kind': 'clock_off', 'text': (
                f'The clock on “{hub.name}” was {_minutes(skew)} {way} at its last sync, so start and submit '
                'times from it may be off. Set the laptop’s date and time.')})

    overrides = list(HubLogReceived.objects.filter(exam_id=exam.pk, kind='clock_override',
                                                   hub_id__in=[h.pk for h in hubs]).select_related('hub'))
    for row in overrides:
        skew = int(row.detail.get('skew_seconds') or 0)
        flags.append({'kind': 'clock_override', 'text': (
            f'Opened on “{row.hub.name}” although its clock was {_minutes(skew)} '
            f'{"ahead" if skew > 0 else "behind"} at its last check. Start and submit times may be off.')})

    sessions = list(ExamSession.objects.filter(exam=exam, device_info__via='hub').select_related('student'))

    # Submitted after the exam had ended.
    if exam.end_time:
        late = [s for s in sessions if s.submitted_at and
                (s.submitted_at - exam.end_time).total_seconds() > LATE_GRACE_SECONDS]
        if late:
            flags.append({'kind': 'after_end', 'text': (
                'Submitted after the exam had ended: ' + ', '.join(sorted(_name(s.student) for s in late)) + '.')})

    # Answer sheets that are nearly the same, wrong answers included.
    questions = {q.pk: q for q in Question.objects.filter(exam=exam)}
    sheets = {}
    for row in ExamAnswer.objects.filter(session__in=[s.pk for s in sessions]).exclude(answer=''):
        sheets.setdefault(row.session_id, {})[row.question_id] = normalise(row.answer)
    by_id = {s.pk: s for s in sessions}
    pairs = []
    for a, b in combinations(sorted(sheets), 2):
        one, two = sheets[a], sheets[b]
        asked = set(one) | set(two)
        same = [q for q in set(one) & set(two) if one[q] == two[q]]
        if len(same) < SIMILAR_MIN_SAME or len(same) / len(asked) < SIMILAR_SHARE:
            continue
        if not any(q in questions and not is_correct(questions[q], one[q]) for q in same):
            continue                     # the same right answers prove nothing
        pairs.append(f'{_name(by_id[a].student)} and {_name(by_id[b].student)} ({len(same)} of {len(asked)})')
    if pairs:
        flags.append({'kind': 'similar_answers', 'text': (
            'Nearly the same answers, wrong answers included: ' + '; '.join(sorted(pairs)) + '. Check where they sat.')})

    # A student freed from a device many times.
    frees = Counter(HubLogReceived.objects.filter(exam_id=exam.pk, kind='device_freed', hub_id__in=[h.pk for h in hubs])
                    .values_list('student_id', flat=True))
    many = {sid: n for sid, n in frees.items() if sid and n >= FREES_TO_FLAG}
    if many:
        names = {u.pk: _name(u) for u in User.objects.filter(pk__in=many, school_id=exam.school_id)}
        flags.append({'kind': 'many_frees', 'text': (
            'Freed from a device more than once: ' + ', '.join(
                sorted(f'{names.get(sid, "a student")} ({n} times)' for sid, n in many.items())) + '.')})
    pins = Counter(HubLogReceived.objects.filter(exam_id=exam.pk, kind='new_pin', hub_id__in=[h.pk for h in hubs])
                   .values_list('student_id', flat=True))
    if pins:
        names = {u.pk: _name(u) for u in User.objects.filter(pk__in=[p for p in pins if p], school_id=exam.school_id)}
        flags.append({'kind': 'new_pins', 'text': (
            'Given a new PIN on the hub (lost slip): ' + ', '.join(
                sorted(names.get(sid, 'a student') + (f' ({n} times)' if n > 1 else '') for sid, n in pins.items()))
            + '. Check each was the right student.')})
    _hub_changes(exam, flags)
    return flags
