"""Open an encrypted school export on a trusted computer.

    venv\\Scripts\\python manage.py open_backup <backup.json> --out <opened.json>

It asks for the passphrase without showing it. It reads and writes files only: it does not
touch the database, so it cannot restore anything. The output is NOT encrypted.
"""
import getpass
import json
from pathlib import Path

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError

from apps.schools.backup import FORMAT, decrypt


class Command(BaseCommand):
    help = 'Decrypt a school export into a readable file. Does not restore or change the database.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('source', help='The downloaded backup file')
        parser.add_argument('--out', required=True, help='Where to write the readable copy (must not exist)')

    def handle(self, *args, **options):
        source, target = Path(options['source']), Path(options['out'])
        if target.exists():
            raise CommandError(f'{target} already exists. Choose a new file name.')
        try:
            wrapper = json.loads(source.read_text(encoding='utf-8'))
            if wrapper.get('format') != FORMAT:
                raise ValueError
        except (OSError, ValueError, AttributeError):
            raise CommandError(f'{source} is not a Clarriva backup file.')
        try:
            payload = decrypt(wrapper, getpass.getpass('Backup passphrase: ').strip())
        except InvalidToken:
            raise CommandError('That passphrase does not open this file, or the file is damaged.')
        except (KeyError, TypeError, ValueError):
            raise CommandError(f'{source} is not a Clarriva backup file.')
        with target.open('x', encoding='utf-8') as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        total = sum(payload.get('counts', {}).values())
        self.stdout.write(f'Wrote {total} records to {target}.')
        self.stdout.write('This copy is NOT encrypted and holds children\'s records. Delete it when you are done.')
