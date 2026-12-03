"""Is the background queue working? Run it on the server: `python manage.py queue_check`."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

STUCK_AFTER = timedelta(minutes=5)       # a task that has waited this long means no worker is taking work


class Command(BaseCommand):
    help = 'Show how background work is set up, what is waiting, what failed lately, and what is scheduled.'

    def handle(self, *args, **options):
        from django_q.models import Failure, OrmQ, Schedule
        out = self.stdout.write
        backend = getattr(settings, 'TASK_BACKEND', 'thread')
        out(f'TASK_BACKEND: {backend}' + ('' if backend == 'queue' else '   <- work runs on a thread, no worker is used'))
        waiting = list(OrmQ.objects.all()[:500])
        out(f'Waiting in the queue: {OrmQ.objects.count()}')
        since = timezone.now() - timedelta(days=1)
        failed = Failure.objects.filter(stopped__gte=since).order_by('-stopped')
        out(f'Failed in the last day: {failed.count()}')
        for task in failed[:5]:
            out(f'  {task.func}  {str(task.result)[:100]}')
        out('Scheduled jobs:')
        for job in Schedule.objects.order_by('name'):
            out(f'  {job.name}: next run {job.next_run:%Y-%m-%d %H:%M} UTC')
        # Finished tasks are not kept (they can hold codes), so a dead worker shows as work that has waited too long.
        oldest = min((q.task['started'] for q in waiting if q.task.get('started')), default=None)
        if backend == 'queue' and oldest is not None and oldest < timezone.now() - STUCK_AFTER:
            out(f'WARNING: the oldest waiting task is {int((timezone.now() - oldest).total_seconds() // 60)} minutes old. '
                'Is the worker running?')
