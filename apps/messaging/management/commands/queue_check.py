"""Is the background queue working? Run it on the server: `python manage.py queue_check`."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = 'Show how background work is set up, what is waiting, and what failed lately.'

    def handle(self, *args, **options):
        from django_q.models import Failure, OrmQ, Success
        out = self.stdout.write
        backend = getattr(settings, 'TASK_BACKEND', 'thread')
        out(f'TASK_BACKEND: {backend}' + ('' if backend == 'queue' else '   <- work runs on a thread, no worker is used'))
        waiting = OrmQ.objects.count()
        out(f'Waiting in the queue: {waiting}')
        since = timezone.now() - timedelta(days=1)
        out(f'Done in the last day: {Success.objects.filter(stopped__gte=since).count()}')
        failed = Failure.objects.filter(stopped__gte=since).order_by('-stopped')
        out(f'Failed in the last day: {failed.count()}')
        for task in failed[:5]:
            out(f'  {task.func}  {str(task.result)[:100]}')
        last = Success.objects.order_by('-stopped').first()
        if backend == 'queue' and waiting and (last is None or last.stopped < timezone.now() - timedelta(minutes=5)):
            out('WARNING: work is waiting and nothing finished in 5 minutes. Is the worker running?')
