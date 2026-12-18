"""Hub side only: add starts and submissions to the hub's log. Does nothing outside hub mode."""
from django.conf import settings
from django.db.models.signals import post_save


def _session_saved(sender, instance, **kwargs):
    if not getattr(settings, 'HUB_MODE', False):
        return
    from .chain import record
    from .models import HubLogEntry

    done = set(HubLogEntry.objects.filter(session_id=instance.pk).values_list('kind', flat=True))
    if instance.started_at and 'started' not in done:
        record('started', exam_id=instance.exam_id, student_id=instance.student_id, session_id=instance.pk)
    if instance.status == 'submitted' and 'submitted' not in done:
        record('submitted', exam_id=instance.exam_id, student_id=instance.student_id, session_id=instance.pk,
               auto=bool(instance.auto_submitted), late=bool(instance.late_submission))


def connect():
    from apps.exams.models import ExamSession
    post_save.connect(_session_saved, sender=ExamSession, dispatch_uid='hub-log-sessions')
