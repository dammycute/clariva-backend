"""What happens when staff close the window or choose Stop. No window code here, so it can be tested.

Rule: while an exam is running the hub is never stopped by a click. Close hides the window and the hub keeps
serving from the notification area. If we cannot tell whether an exam is running, we act as if one is.
"""
import json
import os
from collections import namedtuple
from datetime import timedelta

from django.utils import timezone

Decision = namedtuple('Decision', 'action message')

TELL_ONCE = ('Clarriva Hub is still running so the exam can carry on. Find it near the clock '
             '(the Clarriva icon). Click the icon to open it again.')
STOP_REFUSED = ('An exam is open, so the hub cannot be stopped now. Close the exam on the invigilator screen first, '
                'when everyone has finished.')
STOP_UNSURE = 'The hub could not check whether an exam is open, so it will not stop. Try again in a moment.'

# An exam still marked open this long after its end time is forgotten, not running.
GRACE = timedelta(hours=1)


def on_close(exam_running, told):
    """'quit', 'hide' or 'hide_and_tell' (hide, and explain where the hub went, the first time only)."""
    if exam_running is False:
        return 'quit'
    return 'hide' if told else 'hide_and_tell'


def on_stop(exam_running):
    if exam_running is False:
        return Decision('stop', '')
    return Decision('refuse', STOP_REFUSED if exam_running else STOP_UNSURE)


def _running_query():
    from apps.exams.models import Exam
    from apps.hub.models import HubPack
    cutoff = timezone.now() - GRACE
    packs = HubPack.objects.filter(unlocked_at__isnull=False)
    ids = [p.exam_id for p in packs if p.end_time is None or p.end_time > cutoff]
    return Exam.objects.filter(pk__in=ids).exclude(status='closed').exists()


def exam_is_running():
    """True / False, or None when the database cannot be read."""
    try:
        return bool(_running_query())
    except Exception:       # noqa: BLE001 - the safe answer to any failure is "unknown"
        return None


def _prefs_path(data):
    return os.path.join(data, 'app-settings.json')


def load_prefs(data):
    prefs = {'told_about_tray': False}
    try:
        with open(_prefs_path(data), encoding='utf-8') as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            prefs.update({k: saved[k] for k in prefs if k in saved})
    except (OSError, ValueError):
        pass
    return prefs


def save_prefs(data, prefs):
    with open(_prefs_path(data), 'w', encoding='utf-8') as f:
        json.dump(prefs, f)
