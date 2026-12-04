"""Making a backup in the background, and clearing old ones. Plain functions with simple arguments, so the
worker can run them by name."""
import json
import logging
from datetime import timedelta

from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from . import storage
from .backup import collect, encrypt

logger = logging.getLogger('apps')


def make_backup(file_id):
    """Collect, lock and store one school's file. The row says how it went; a failure is final (no retry)."""
    from .models import BackupFile
    row = BackupFile.objects.select_related('school').filter(pk=file_id).first()
    if row is None or row.status != 'waiting':
        return
    try:
        wrapper = encrypt(collect(row.school_id), row.sealed_passphrase)
        data = json.dumps(wrapper, cls=DjangoJSONEncoder, ensure_ascii=False).encode('utf-8')
        key = f'{row.school_id}/{timezone.now():%Y-%m-%d}-{row.pk}.json'
        storage.put(key, data)
        row.object_key, row.size, row.status = key, len(data), 'done'
    except Exception as exc:
        logger.exception('Backup %s failed', file_id)
        row.status, row.reason = 'failed', type(exc).__name__[:100]
    row.sealed_passphrase = ''                       # the passphrase is not kept once it has been used
    row.finished_at = timezone.now()
    row.save()


def purge_old_backups(days=storage.KEEP_DAYS):
    """Delete files older than a week from the bucket, and their rows. A file that cannot be deleted is kept
    and tried again tomorrow."""
    from .models import BackupFile
    gone = 0
    for row in BackupFile.objects.filter(created_at__lt=timezone.now() - timedelta(days=days)):
        try:
            if row.object_key:
                storage.remove(row.object_key)
        except Exception:
            logger.exception('Could not delete backup %s', row.pk)
            continue
        row.delete()
        gone += 1
    return gone
