"""Hub side: bring the laptop's exam packs up to date with the cloud.

Only packs that changed are downloaded. A pack is frozen once its exam is unlocked or a student has started it:
the hub keeps that version, whatever changes in the cloud, so every student sits the same paper.
"""
from dataclasses import dataclass, field

from django.utils.dateparse import parse_datetime

from .local import current_packs, purge_old_logins
from .client import CloudError, call
from .models import HubPack
from .packs import ENGINE_VERSION


@dataclass
class SyncReport:
    downloaded: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)
    kept_frozen: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    problems: list = field(default_factory=list)


def is_frozen(pack: HubPack) -> bool:
    from apps.exams.models import ExamSession
    return bool(pack.unlocked_at) or ExamSession.objects.filter(exam_id=pack.exam_id).exists()


def apply_reopen(pack: HubPack, asked) -> None:
    """A Clarriva admin asked for this exam to be opened again (the count went up): open it, and log it.
    Attempts the close handed in stay handed in. An older Clarriva sends no count, which changes nothing."""
    from apps.exams.models import Exam

    from .chain import record
    if isinstance(asked, bool) or not isinstance(asked, int) or asked <= pack.reopened:
        return
    reopened = Exam.objects.filter(pk=pack.exam_id, status='closed').update(status='published', closed_at=None)
    HubPack.objects.filter(pk=pack.pk).update(reopened=asked)
    pack.reopened = asked
    if reopened:
        record('exam_reopened', exam_id=pack.exam_id)


def sync_packs() -> SyncReport:
    report = SyncReport()
    listing = call('GET', '/api/hub/packs/')['packs']
    wanted = {p['exam_id']: p for p in listing}

    for pack in current_packs():          # a former school's opened exams are left alone, and not reported
        if str(pack.exam_id) in wanted:
            continue
        if is_frozen(pack):
            report.kept_frozen.append(pack.title)
        else:
            report.removed.append(pack.title)
            pack.delete()

    for exam_id, info in wanted.items():
        local = HubPack.objects.filter(exam_id=exam_id).first()
        if local:
            apply_reopen(local, info.get('reopened'))
        if local and local.content_hash == info['content_hash']:
            report.unchanged.append(local.title)
            continue
        if local and is_frozen(local):
            report.kept_frozen.append(local.title)
            continue
        if info['min_engine'] > ENGINE_VERSION:
            report.problems.append(f'{info["title"]}: needs a newer hub app. Update the hub app, then sync again.')
            continue
        try:
            data = call('GET', f'/api/hub/packs/{exam_id}/')
        except CloudError as exc:
            report.problems.append(f'{info["title"]}: {exc}')
            continue
        HubPack.objects.update_or_create(exam_id=exam_id, defaults={
            'version': data['version'], 'content_hash': data['content_hash'], 'min_engine': data['min_engine'],
            'title': data['title'], 'duration_mins': data['duration_mins'],
            'start_time': parse_datetime(data['start_time']) if data['start_time'] else None,
            'end_time': parse_datetime(data['end_time']) if data['end_time'] else None,
            'nonce': data['nonce'], 'ciphertext': data['ciphertext'], 'unlocked_at': None,
            'unlock_salt': (data.get('unlock') or {}).get('salt', ''),
            'unlock_nonce': (data.get('unlock') or {}).get('nonce', ''),
            'unlock_wrapped': (data.get('unlock') or {}).get('wrapped', ''),
            'principal_name': '',
            'officer_name': (data.get('unlock') or {}).get('officer_name', ''),
            'reopened': info.get('reopened') if isinstance(info.get('reopened'), int) else 0,
        })
        report.downloaded.append(data['title'])
    purge_old_logins()
    return report
