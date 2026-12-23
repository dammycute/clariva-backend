"""Hub side: send the attempts sat on this laptop to Clarriva.

Every submitted attempt is in the outbox until Clarriva says it has it (or keeps another copy for good). Attempts whose time ran out are closed
first, so nobody is left out; attempts still running wait for the next sync. Sending is safe to repeat: the
attempt's own id is the key, so a retry after a dropped connection never counts twice.
"""
import hashlib
import json
from dataclasses import dataclass, field

from django.utils import timezone

from .client import CloudError, call
from .local import current_packs
from .models import HubPack, HubResultSent
from .results import FINAL_REFUSALS

BATCH = 50


@dataclass
class ResultsReport:
    sent: int = 0
    already_there: int = 0
    refused: list = field(default_factory=list)       # (student name, exam title, reason)
    waiting: int = 0                                  # still writing: sent at a later sync
    clock_skew_seconds: int | None = None


def attempt_record(session) -> dict:
    """What Clarriva needs to mark and keep one attempt. No score: the hub has none."""
    saved = {str(a.question_id): a.answer for a in session.saved_answers.all()}
    answers = {**saved, **{str(k): v for k, v in (session.answers or {}).items()}}
    pack = HubPack.objects.filter(exam_id=session.exam_id).first()
    record = {
        'session_id': str(session.pk), 'exam_id': str(session.exam_id), 'student_id': str(session.student_id),
        'pack_version': pack.version if pack else None,
        'started_at': session.started_at.isoformat() if session.started_at else None,
        'submitted_at': session.submitted_at.isoformat() if session.submitted_at else None,
        'deadline': session.deadline.isoformat() if session.deadline else None,
        'answers': answers, 'question_order': session.question_order,
        'tab_switches': session.tab_switches, 'late_submission': session.late_submission,
        'auto_submitted': session.auto_submitted,
    }
    record['content_hash'] = content_hash(record)
    return record


def content_hash(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != 'content_hash'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _settled(refused, handled_at) -> bool:
    """Clarriva needs nothing more for this attempt: it was accepted, refused for a reason nothing can change,
    or refused and marked as handled by the exam teacher."""
    return not refused or refused in FINAL_REFUSALS or bool(handled_at)


def outbox():
    """Records of the submitted attempts Clarriva does not have yet (or that changed since they were sent)."""
    from apps.exams.models import ExamSession
    # Any refusal that is not settled (a missing slip, a damaged copy) stays waiting and goes again at the next sync.
    sent = {sid: digest for sid, digest, refused, handled in HubResultSent.objects.values_list(
        'session_id', 'content_hash', 'refused', 'handled_at') if _settled(refused, handled)}
    records = []
    for session in (ExamSession.objects.filter(status='submitted', exam_id__in=current_packs().values('exam_id'))
                    .prefetch_related('saved_answers').order_by('submitted_at')):
        record = attempt_record(session)
        if sent.get(session.pk) != record['content_hash']:
            records.append(record)
    return records


def _keep_results_key(key):
    from .models import HubIdentity
    if key:
        HubIdentity.objects.exclude(results_public_key=key).update(results_public_key=key)


def send_results() -> ResultsReport:
    """Close attempts whose time is up, then send everything in the outbox."""
    from apps.exams.cbt import close_overdue_sessions
    from apps.exams.models import ExamSession

    report = ResultsReport()
    close_overdue_sessions()
    records = outbox()
    for i in range(0, len(records), BATCH):
        batch = records[i:i + BATCH]
        names = {}
        reply = call('POST', '/api/hub/results/', {'hub_time': timezone.now().isoformat(), 'results': batch})
        report.clock_skew_seconds = reply.get('clock_skew_seconds')
        _keep_results_key(reply.get('results_key'))
        hashes = {r['session_id']: r['content_hash'] for r in batch}
        for row in reply.get('results', []):
            sid, outcome = row['session_id'], row['outcome']
            if sid not in hashes:
                continue
            reason = row.get('reason', '') if outcome == 'refused' else ''
            # A refusal that can still change is kept so the screen can list it, but it is not settled: it stays in
            # the outbox and goes again next sync. A new refusal always clears an old "handled".
            HubResultSent.objects.update_or_create(session_id=sid, defaults={
                'content_hash': hashes[sid], 'refused': reason, 'handled_at': None})
            if outcome == 'saved':
                report.sent += 1
            elif outcome == 'already_there':
                report.already_there += 1
            else:
                if not names:
                    names = {str(s.pk): (s.student.get_full_name() or s.student.username, s.exam.title)
                             for s in ExamSession.objects.filter(pk__in=list(hashes)).select_related('student', 'exam')}
                who, title = names.get(sid, ('A student', 'an exam'))
                report.refused.append((who, title, row.get('reason', '')))
    if not records:
        from .models import HubIdentity
        if HubIdentity.objects.filter(results_public_key='').exists():
            _keep_results_key(call('GET', '/api/hub/whoami/').get('results_key'))
    report.waiting = ExamSession.objects.filter(status='active').count()
    return report


def needing_attention(waiting_records=None) -> list:
    """Refused results still waiting that the exam teacher may want to look at: who, which exam, why."""
    from apps.exams.models import ExamSession
    waiting = {r['session_id']: r['content_hash'] for r in (outbox() if waiting_records is None else waiting_records)}
    # Only a refusal of the copy that is waiting now: an attempt that changed since is tried again at the next sync.
    rows = {str(r.session_id): r for r in HubResultSent.objects.exclude(refused='')
            if not _settled(r.refused, r.handled_at) and waiting.get(str(r.session_id)) == r.content_hash}
    if not rows:
        return []
    return [{'session_id': str(s.pk), 'student': s.student.get_full_name() or s.student.username,
             'exam': s.exam.title, 'reason': rows[str(s.pk)].refused}
            for s in ExamSession.objects.filter(pk__in=list(rows)).select_related('student', 'exam')
            .order_by('submitted_at')]


__all__ = ['CloudError', 'ResultsReport', 'attempt_record', 'needing_attention', 'outbox', 'send_results']
