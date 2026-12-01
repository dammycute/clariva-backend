from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.accounts'

    def ready(self):
        from apps.accounts import access_status  # noqa: F401  connects the status rule
        from apps import history  # noqa: F401  stops deletes that would wipe records
