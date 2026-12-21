"""Hub side: the health page on the laptop. One list of checks, each with a green, amber or red dot, what it
found, and one line on what to do. Nothing secret or personal: no names, codes or keys."""
import shutil
from pathlib import Path

from django.conf import settings
from django.utils import timezone

APP_VERSION = '0.4'          # keep the same as AppVersion in hub_app/windows/installer/clarriva-hub.iss (a test checks)
SYNC_FRESH_MINUTES = 120
DISK_AMBER_GB = 5
DISK_RED_GB = 1
LEVELS = ('green', 'amber', 'red')


def _item(key, label, level, value, advice=''):
    return {'key': key, 'label': label, 'level': level, 'value': value, 'advice': advice if level != 'green' else ''}


def _ago(moment, now) -> str:
    minutes = int((now - moment).total_seconds() // 60)
    if minutes < 1:
        return 'just now'
    if minutes < 60:
        return f'{minutes} min ago'
    if minutes < 60 * 48:
        return f'{minutes // 60} h ago'
    return f'{minutes // 1440} days ago'


def _disk(path):
    try:
        free = shutil.disk_usage(path).free
    except OSError:
        return _item('disk', 'Disk space', 'amber', 'could not be read',
                     'Check that the laptop has room left (at least a few GB) before the exam.')
    gb = free / 2 ** 30
    value = f'{gb:.1f} GB free'
    if gb < DISK_RED_GB:
        return _item('disk', 'Disk space', 'red', value, 'Almost full. Free up space on this laptop before the exam.')
    if gb < DISK_AMBER_GB:
        return _item('disk', 'Disk space', 'amber', value, 'Getting low. Delete files you do not need.')
    return _item('disk', 'Disk space', 'green', value)


def _sync_item(s, now):
    ok, tried = s['last_ok_at'], s['last_try_at']
    if ok is None:
        return _item('sync', 'Last sync', 'red', 'never',
                     'Connect to the internet and press Sync now to download the exams.')
    if tried and tried > ok and s['last_error']:
        return _item('sync', 'Last sync', 'amber', f'last worked {_ago(ok, now)}; the latest try failed',
                     'Check the internet connection, then press Sync now.')
    if (now - ok).total_seconds() > SYNC_FRESH_MINUTES * 60:
        return _item('sync', 'Last sync', 'amber', _ago(ok, now),
                     'Connect to the internet and press Sync now so Clarriva has the latest results.')
    return _item('sync', 'Last sync', 'green', _ago(ok, now))


def _results_item(s):
    waiting, attention = s['results_waiting'], s['needs_attention_count']
    if attention:
        return _item('results', 'Results', 'red', f'{waiting} waiting, {attention} need attention',
                     'Open the sync card and look at the results that need attention.')
    if waiting:
        return _item('results', 'Results', 'amber', f'{waiting} waiting to be sent',
                     'Connect to the internet and press Sync now, or save the results file to a USB stick.')
    return _item('results', 'Results', 'green', 'nothing waiting')


def _clock_item(s):
    if s['clock_skew_seconds'] is None:
        return _item('clock', 'Laptop clock', 'amber', 'not checked yet',
                     'Sync once, so the clock can be compared with Clarriva.')
    if s['clock_off']:
        return _item('clock', 'Laptop clock', 'red', f'about {abs(s["clock_skew_seconds"]) // 60} min out',
                     'Set the date and time on this laptop to the correct time (turn on automatic time).')
    return _item('clock', 'Laptop clock', 'green', 'correct')


def health(now=None) -> dict:
    from apps.accounts.models import User

    from .agent import status
    from .models import HubPack, HubPin

    now = now or timezone.now()
    s = status()
    paired = s['paired']
    packs, opened = HubPack.objects.count(), HubPack.objects.filter(unlocked_at__isnull=False).count()
    name = settings.DATABASES['default'].get('NAME')
    signed_in = User.objects.filter(pk__in=HubPin.objects.values('student_id')).exclude(session_device='').count()
    items = [
        _item('paired', 'Paired with Clarriva', 'green' if paired else 'red',
              'paired with ' + (s['school'] or 'your school') if paired else 'not paired',
              'Pair this laptop with your school first: ask the school admin for a pairing code.'),
        _sync_item(s, now),
        _results_item(s),
        _clock_item(s),
        _item('exams', 'Exams', 'green' if packs else 'amber', f'{packs} on this laptop, {opened} opened',
              'No exams here yet. Press Sync now while online.'),
        _disk(Path(str(name)).parent if name else Path.cwd()),
        _item('version', 'Hub version', 'green', APP_VERSION),
        _item('devices', 'Devices', 'green', f'{signed_in} signed in'),
    ]
    return {'level': max(items, key=lambda i: LEVELS.index(i['level']))['level'], 'items': items, 'checked_at': now}
