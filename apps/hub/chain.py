"""The hub's tamper record: a numbered log where each entry holds the fingerprint of the one before.

Hub side, `record()` adds an entry for each thing that matters (exam opened, wrong codes, invigilator back in,
student signed in, started, submitted, device freed). The log goes to Clarriva with every sync and in the USB
file. Cloud side, `receive_log()` checks each entry's fingerprint and that it joins on to what Clarriva already
has. An entry that does not join is kept and shown as a warning; it never changes results.

Plain limit: this proves nothing was changed after Clarriva last saw the log. Someone in full control of the
laptop before the first sync could write a whole new log. Syncing often keeps that window short.
"""
import hashlib
import json
import threading
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

START = '0' * 64          # what the first entry's "one before" is
BATCH = 500               # entries per sync request
MAX_PER_CALL = 1000
KINDS = {'exam_opened', 'invigilator_in', 'wrong_codes', 'signed_in', 'started', 'submitted', 'device_freed',
         'new_pin', 'clock_override', 'unpaired', 'result_handled', 'time_extended', 'exam_closed', 'exam_reopened'}

_lock = threading.Lock()


def entry_hash(entry: dict) -> str:
    """The fingerprint of an entry: everything in it, including the one before's fingerprint."""
    body = {k: entry.get(k) for k in ('seq', 'at', 'kind', 'exam_id', 'student_id', 'session_id', 'detail',
                                      'prev_hash')}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _id(value):
    return str(value) if value else None


# ── Hub side ─────────────────────────────────────────────────────

def record(kind, exam_id=None, student_id=None, session_id=None, **detail):
    """Add an entry to the hub's log. Does nothing outside hub mode."""
    if not getattr(settings, 'HUB_MODE', False):
        return None
    from .models import HubLogEntry

    with _lock, transaction.atomic():
        last = HubLogEntry.objects.order_by('-seq').first()
        entry = {'seq': (last.seq + 1) if last else 1, 'at': timezone.now().isoformat(), 'kind': kind,
                 'exam_id': _id(exam_id), 'student_id': _id(student_id), 'session_id': _id(session_id),
                 'detail': detail, 'prev_hash': last.hash if last else START}
        entry['hash'] = entry_hash(entry)
        return HubLogEntry.objects.create(**{**entry, 'at': parse_datetime(entry['at'])})


def as_dict(row) -> dict:
    return {'seq': row.seq, 'at': row.at.isoformat(), 'kind': row.kind, 'exam_id': _id(row.exam_id),
            'student_id': _id(row.student_id), 'session_id': _id(row.session_id), 'detail': row.detail,
            'prev_hash': row.prev_hash, 'hash': row.hash}


def entries(after=0):
    from .models import HubLogEntry
    return [as_dict(r) for r in HubLogEntry.objects.filter(seq__gt=after).order_by('seq')]


def send_log() -> int:
    """Send the entries Clarriva does not have yet. Returns how many went."""
    from .agent import state
    from .client import call

    row = state()
    sent = 0
    while True:
        batch = entries(row.log_sent_seq)[:BATCH]
        if not batch:
            return sent
        reply = call('POST', '/api/hub/log/', {'entries': batch})
        through = int(reply.get('through') or 0)
        if through <= row.log_sent_seq:
            return sent
        sent += sum(e['seq'] <= through for e in batch)
        row.log_sent_seq = through
        row.save(update_fields=['log_sent_seq'])


# ── Cloud side ───────────────────────────────────────────────────

def _clean(entry):
    """The entry with its values checked, or None when it is not a log entry at all."""
    if not isinstance(entry, dict):
        return None
    try:
        seq = int(entry.get('seq'))
        at = parse_datetime(str(entry.get('at')))
        ids = {k: (str(uuid.UUID(str(entry[k]))) if entry.get(k) else None)
               for k in ('exam_id', 'student_id', 'session_id')}
    except (TypeError, ValueError):
        return None
    detail = entry.get('detail')
    kind, prev, digest = entry.get('kind'), entry.get('prev_hash'), entry.get('hash')
    if (seq < 1 or at is None or kind not in KINDS or not isinstance(detail, dict)
            or len(json.dumps(detail)) > 2000 or not all(isinstance(h, str) and len(h) == 64 for h in (prev, digest))):
        return None
    return {'seq': seq, 'at': entry.get('at'), 'kind': kind, **ids, 'detail': detail, 'prev_hash': prev,
            'hash': digest}


def receive_log(hub, items, via='sync') -> int:
    """Keep a hub's log entries, checking each joins on. Returns the highest number taken (0 if none)."""
    from .models import HubLogReceived

    clean = sorted(filter(None, map(_clean, items or [])), key=lambda e: e['seq'])
    through = 0
    with transaction.atomic():
        for entry in clean:
            have = list(HubLogReceived.objects.filter(hub=hub, seq=entry['seq']))
            through = max(through, entry['seq'])
            if any(h.hash == entry['hash'] for h in have):
                continue                                          # already here
            if entry_hash(entry) != entry['hash']:
                problem = 'changed'
            elif have:
                problem = 'rewritten'                             # Clarriva had a different entry with this number
            elif entry['seq'] == 1:
                problem = '' if entry['prev_hash'] == START else 'changed'
            else:
                before = HubLogReceived.objects.filter(hub=hub, seq=entry['seq'] - 1)
                if not before.exists():
                    problem = 'gap'
                else:
                    problem = '' if before.filter(hash=entry['prev_hash']).exists() else 'changed'
            HubLogReceived.objects.create(
                hub=hub, seq=entry['seq'], at=parse_datetime(entry['at']), kind=entry['kind'],
                exam_id=entry['exam_id'], student_id=entry['student_id'], session_id=entry['session_id'],
                detail=entry['detail'], prev_hash=entry['prev_hash'], hash=entry['hash'], joins=not problem,
                problem=problem, via=via)
    return through
