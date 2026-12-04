"""The jobs the worker runs on a schedule. Plain functions, so the queue can call them by name.

`ensure_schedules` lists them in the database after every migrate. A schedule that is already there is left alone,
so it can be paused or moved from the Django admin without a release undoing that.
"""
import logging
from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.utils import timezone

logger = logging.getLogger('apps')

ABSENT_DAYS = 3                    # tell the family on the day a run of absences reaches this many school days

# (name, function, hour and minute in UTC). Nigeria is UTC+1, so 00:10 UTC is shortly after midnight there.
SCHEDULES = (
    ('follow-the-date', 'apps.jobs.follow_the_date', time(0, 10)),
    ('purge-failed-tasks', 'apps.jobs.purge_failed_tasks', time(3, 0)),
    ('purge-old-backups', 'apps.schools.backup_jobs.purge_old_backups', time(3, 30)),
    ('billing-reminders', 'apps.jobs.billing_reminders', time(6, 0)),
    ('absence-alerts', 'apps.jobs.absence_alerts', time(14, 0)),
)


def follow_the_date():
    """Move every automatic school to its new term, at the turn of the day, not on someone's first request."""
    from apps.schools.models import School
    from apps.schools.session import apply_auto_session
    moved = 0
    for school in School.objects.filter(session_auto=True):
        try:
            moved += bool(apply_auto_session(school))
        except Exception:
            logger.exception('Could not update the term of school %s', school.pk)
    return moved


def purge_failed_tasks(days=2):
    """A failed task keeps its arguments, which can hold a sign-in code. Look at failures within a day or two."""
    from django_q.models import Failure
    deleted, _ = Failure.objects.filter(stopped__lt=timezone.now() - timedelta(days=days)).delete()
    return deleted


def billing_reminders():
    from apps.billing.reminders import run
    return run()


def absence_alerts(today=None):
    """Tell the family on the day a student's run of absences reaches three recorded school days.

    Only a run that is still current counts (the latest record is today or yesterday). It is sent once, on the day
    the run reaches exactly three, and only if the school has switched this kind of message on."""
    from apps.accounts.models import User
    from apps.attendance.models import Attendance
    from apps.messaging import events
    from apps.schools.models import School

    today = today or timezone.localdate()
    told = 0
    for school in School.objects.filter(status='active'):
        records = (Attendance.objects.filter(school=school, date__gte=today - timedelta(days=14), date__lte=today)
                   .order_by('student_id', '-date').values_list('student_id', 'date', 'status'))
        runs, seen, days = {}, set(), set()
        for student_id, day, status in records:
            if student_id in seen or (student_id, day) in days:
                continue                                            # ended already, or a second class that day
            days.add((student_id, day))
            runs.setdefault(student_id, [day, 0])
            if status == 'absent':
                runs[student_id][1] += 1
            else:
                seen.add(student_id)                                # a present or late day ends the run
        due = [sid for sid, (latest, count) in runs.items()
               if count == ABSENT_DAYS and latest >= today - timedelta(days=1)]
        for student in User.objects.filter(pk__in=due, school=school, is_active=True):
            told += bool(events.safely(events.repeated_absence, school, student, ABSENT_DAYS))
    return told


def ensure_schedules(**_):
    """Put the jobs above in the database, once. Run after every migrate."""
    from django_q.models import Schedule
    now = timezone.now()
    for name, func, at in SCHEDULES:
        first = datetime.combine(now.date(), at, tzinfo=dt_timezone.utc)
        if first <= now:
            first += timedelta(days=1)
        Schedule.objects.get_or_create(name=name, defaults=dict(
            func=func, schedule_type=Schedule.DAILY, next_run=first, repeats=-1))
