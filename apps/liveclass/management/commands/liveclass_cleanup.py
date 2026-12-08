"""Delete class recordings older than LIVECLASS_RECORDING_DAYS (plan section 4: "deleted after a set time").

Run once a day (cron or the background queue's schedule)."""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.liveclass import livekit
from apps.liveclass.models import LiveClass


class Command(BaseCommand):
    help = 'Delete old live class recordings from R2.'

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(days=settings.LIVECLASS_RECORDING_DAYS)
        old = LiveClass.objects.exclude(recording_key='').filter(ended_at__lt=cutoff)
        deleted = 0
        for c in old:
            try:
                livekit.delete_recording(c.recording_key)
            except Exception as exc:          # keep going; it is tried again tomorrow
                self.stderr.write(f'{c.pk}: {exc}')
                continue
            c.recording_key = ''
            c.save(update_fields=['recording_key'])
            deleted += 1
        self.stdout.write(f'{deleted} recording(s) deleted.')
