"""Owner check: platform admins that cannot sign in but still hold the role.

A pasted restore file could create a ``super_admin`` with an empty password. This
command only reads and prints; it changes nothing. The owner can then remove or fix
any account that should not be there.

Run it from ``backend/``:

    venv\\Scripts\\python manage.py list_platform_admins_without_password
"""
from django.core.management.base import BaseCommand

from apps.accounts.models import User


class Command(BaseCommand):
    help = 'List platform admins (super_admin) without a usable password. Changes nothing.'

    def handle(self, *args, **options):
        admins = User.objects.filter(role='super_admin').order_by('email', 'username')
        unusable = [user for user in admins if not user.password or not user.has_usable_password()]

        if not unusable:
            self.stdout.write('No platform admin is without a usable password.')
            return

        self.stdout.write(f'{len(unusable)} platform admin(s) without a usable password:')
        for user in unusable:
            label = user.email or user.username or '(no email or username)'
            self.stdout.write(f'  {label}  id={user.id}  active={user.is_active}')
