from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.contrib.contenttypes.models import ContentType
from .models import ActivityLog
import threading
from contextlib import contextmanager

# A student's own practice is not school business worth logging.
_IGNORE_MODELS = {'ActivityLog', 'Session', 'LogEntry', 'ContentType', 'Token', 'PracticeAttempt', 'PracticeAnswer'}
_thread_local = threading.local()


def get_current_request():
    return getattr(_thread_local, 'request', None)


def _actor(request, user, action):
    """(user, school) to log against, or None when the signed-in user no longer exists. Whether they and their
    school still exist is looked up once per request, not at every save; a delete looks again, since it is the one
    thing that can remove them."""
    cached = getattr(_thread_local, 'actor', None)
    if action != 'delete' and cached is not None and cached[0] is request:
        return cached[1]
    result = None
    if user.__class__.objects.filter(pk=user.pk).exists():
        school = getattr(user, 'school', None)
        if school and not school.__class__.objects.filter(pk=school.pk).exists():
            school = None
        result = (user, school)
    _thread_local.actor = None if action == 'delete' else (request, result)
    return result


@contextmanager
def batched_activity_log():
    """Collect the activity rows of a bulk job and write them in one go when it finishes well (and drop them if
    it fails, since its changes are rolled back too). Without this a class of 100 students means hundreds of
    one-row writes."""
    outer = getattr(_thread_local, 'batch', None)
    if outer is not None:           # already inside one: the outer one writes
        yield
        return
    _thread_local.batch = []
    try:
        yield
        rows = _thread_local.batch
    finally:
        _thread_local.batch = None
    if rows:
        ActivityLog.objects.bulk_create(rows, batch_size=500)


def log_activity(sender, instance, action, request=None, **kwargs):
    model_name = sender.__name__
    if model_name in _IGNORE_MODELS:
        return
    user = getattr(request, 'user', None) if request else None
    if not user or not user.is_authenticated:
        return
    actor = _actor(request, user, action)
    if actor is None:
        return
    user, school = actor
    row = ActivityLog(
        school=school,
        user=user,
        action=action,
        model_name=model_name,
        object_id=str(instance.pk) if instance.pk else None,
        object_repr=str(instance)[:255],
        ip_address=request.META.get('REMOTE_ADDR', '')[:45] if request else None,
    )
    batch = getattr(_thread_local, 'batch', None)
    if batch is not None:
        batch.append(row)
    else:
        row.save()


# Auto-log all model saves and deletes (excluding ignored models)
ALL_MODELS = None  # Will be populated after Django apps are ready


@receiver(post_save)
def auto_log_save(sender, instance, created, **kwargs):
    if sender.__name__ in _IGNORE_MODELS:
        return
    request = get_current_request()
    action = 'create' if created else 'update'
    log_activity(sender, instance, action, request)


@receiver(post_delete)
def auto_log_delete(sender, instance, **kwargs):
    if sender.__name__ in _IGNORE_MODELS:
        return
    request = get_current_request()
    log_activity(sender, instance, 'delete', request)


class RequestMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _thread_local.request = request
        _thread_local.actor = None
        _thread_local.batch = None
        try:
            return self.get_response(request)
        finally:
            # The request is over: a later save (a test, a script) must not be logged against its user.
            _thread_local.request = None
            _thread_local.actor = None
            _thread_local.batch = None
