"""Hub side: syncing with Clarriva, by the button or by itself.

One sync = send the finished attempts (outbox.py), then bring the exam packs up to date (sync.py). It is the
same whether the exam teacher presses "Sync now", `hub_sync` runs, or the hub tries by itself every few minutes
while it runs (so a minute on a phone hotspot is enough). Only one sync runs at a time. The outcome is kept for
the invigilator screen.
"""
import logging
import os
import sys
import threading
import time

from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from .client import CloudError, identity
from .models import HubSyncState

log = logging.getLogger(__name__)

AUTO_EVERY_SECONDS = 180
CLOCK_WARN_SECONDS = 120
CLOCK_BLOCK_SECONDS = 300          # opening an exam asks to fix the clock first beyond this
_lock = threading.Lock()
_auto = {'on': False}


class SyncBusy(Exception):
    """Another sync is running."""


def state() -> HubSyncState:
    return HubSyncState.objects.first() or HubSyncState.objects.create()


def check_clock() -> int:
    """Compare this laptop's clock with Clarriva's and keep the difference (seconds; positive = laptop ahead).
    Asks the open time endpoint, not a signed call: Clarriva refuses signed calls from a clock more than five minutes
    off, which is exactly the clock this has to measure. Raises CloudError when Clarriva cannot be reached."""
    from .client import cloud_time

    sent = timezone.now()
    server = cloud_time()
    got = timezone.now()
    skew = round(((sent + (got - sent) / 2) - server).total_seconds())     # half the trip each way
    row = state()
    row.clock_skew_seconds, row.clock_checked_at = skew, got
    row.save(update_fields=['clock_skew_seconds', 'clock_checked_at'])
    return skew


def clock_problem():
    """(skew seconds, text) when the last check found the clock too far off to open an exam, else None."""
    skew = state().clock_skew_seconds
    if skew is None or abs(skew) <= CLOCK_BLOCK_SECONDS:
        return None
    minutes = round(abs(skew) / 60)
    return skew, (f'This laptop\'s clock was {minutes} minutes {"ahead of" if skew > 0 else "behind"} Clarriva at '
                  'the last check. The laptop clock is the exam clock, so set the right date and time in Windows, '
                  'sync, then open the exam.')


def sync_all() -> dict:
    """Send results, then update packs. Returns a summary; raises CloudError (kept as the last error) or SyncBusy."""
    from .chain import send_log
    from .outbox import send_results
    from .sync import sync_packs

    if not _lock.acquire(blocking=False):
        raise SyncBusy('A sync is already running.')
    row = state()
    try:
        row.last_try_at = timezone.now()
        try:
            check_clock()
            results = send_results()
            log_sent = send_log()
            packs = sync_packs()
        except CloudError as exc:
            row.last_error = str(exc)[:300]
            row.save(update_fields=['last_try_at', 'last_error'])
            raise
        summary = {
            'sent': results.sent, 'already_there': results.already_there, 'still_writing': results.waiting,
            'refused': [{'student': who, 'exam': title, 'reason': why} for who, title, why in results.refused],
            'downloaded': packs.downloaded, 'unchanged': packs.unchanged, 'kept': packs.kept_frozen,
            'removed': packs.removed, 'problems': packs.problems, 'log_sent': log_sent,
        }
        row.last_ok_at, row.last_error, row.last_summary = timezone.now(), '', summary
        # Only these fields: check_clock and send_log keep their own on the same row.
        row.save(update_fields=['last_try_at', 'last_ok_at', 'last_error', 'last_summary'])
        return summary
    finally:
        _lock.release()


def status() -> dict:
    """What the invigilator screen shows about syncing."""
    from apps.exams.models import ExamSession
    from .local import current_packs
    from .outbox import needing_attention, outbox

    me, row = identity(), state()
    waiting = outbox() if me else []
    attention = needing_attention(waiting) if me else []
    skew = row.clock_skew_seconds
    return {
        'paired': bool(me), 'school': me.school_name if me else '',
        'hub_time': timezone.now(), 'last_try_at': row.last_try_at, 'last_ok_at': row.last_ok_at,
        'last_error': row.last_error, 'last_summary': row.last_summary,
        'clock_skew_seconds': skew, 'clock_off': skew is not None and abs(skew) > CLOCK_WARN_SECONDS,
        'clock_checked_at': row.clock_checked_at,
        'results_waiting': len(waiting),
        'needs_attention': attention, 'needs_attention_count': len(attention),
        'still_writing': ExamSession.objects.filter(status='active').count(),
        'exams_on_hub': current_packs().count(), 'syncing': _lock.locked(),
        'auto_every_seconds': AUTO_EVERY_SECONDS, 'auto_on': _auto['on'],
    }


def _loop():
    while True:
        time.sleep(AUTO_EVERY_SECONDS)
        close_old_connections()
        try:
            if identity():
                sync_all()
        except (CloudError, SyncBusy):
            pass                                   # offline or already syncing: try again next time
        except Exception:                          # never let the loop die
            log.exception('Automatic hub sync failed')
        finally:
            close_old_connections()


def start_auto_sync(force=False) -> bool:
    """Start the background sync when the hub's server runs. Not in tests, migrations or other commands.
    `hub_serve` starts it itself (force); with `runserver` it starts from the app's ready()."""
    if not getattr(settings, 'HUB_MODE', False) or os.environ.get('HUB_AUTOSYNC', '1') == '0' or _auto['on']:
        return False
    if not force:
        if 'runserver' not in sys.argv:
            return False
        if '--noreload' not in sys.argv and os.environ.get('RUN_MAIN') != 'true':
            return False                           # the autoreloader's watcher process: only its child serves
    threading.Thread(target=_loop, name='hub-auto-sync', daemon=True).start()
    _auto['on'] = True
    return True
