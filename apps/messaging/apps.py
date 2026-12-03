from django.apps import AppConfig


class MessagingConfig(AppConfig):
    name = 'apps.messaging'
    default_auto_field = 'django.db.models.BigAutoField'

    def ready(self):
        from django.apps import apps as registry
        from django.db.models.signals import post_migrate

        from . import signals  # noqa: F401
        from apps.jobs import ensure_schedules
        # Once the queue's own tables exist, list the scheduled jobs (apps/jobs.py).
        post_migrate.connect(ensure_schedules, sender=registry.get_app_config('django_q'),
                             dispatch_uid='clarriva-schedules')
