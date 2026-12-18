from django.apps import AppConfig


class HubConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.hub'

    def ready(self):
        # On the hub laptop: sync with Clarriva by itself every few minutes while the server runs (agent.py).
        from .agent import start_auto_sync
        from .signals import connect
        connect()                     # on the hub, starts and submissions go into its tamper record
        start_auto_sync()
