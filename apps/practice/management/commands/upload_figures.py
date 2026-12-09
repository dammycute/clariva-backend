"""Upload past-question pictures to their public R2 bucket.

    python manage.py upload_figures ../question-bank/figures

The folder holds `practice/waec/<subject>/<file>.png`, the same paths the questions keep, so a question's
'/practice/waec/...' picture is found at PRACTICE_FIGURES_URL + that path.
"""
import mimetypes
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Upload past-question pictures to the PRACTICE_FIGURES_BUCKET R2 bucket.'

    def add_arguments(self, parser):
        parser.add_argument('folder', help='The folder that holds practice/...')

    def handle(self, *args, folder, **options):
        if not all((settings.R2_ACCOUNT_ID, settings.R2_ACCESS_KEY_ID, settings.R2_SECRET_ACCESS_KEY,
                    settings.PRACTICE_FIGURES_BUCKET)):
            raise CommandError('Set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY and PRACTICE_FIGURES_BUCKET.')
        root = Path(folder)
        files = [p for p in root.rglob('*') if p.is_file()]
        if not files:
            raise CommandError(f'No files under {root}.')
        from apps.liveclass.livekit import _r2
        client = _r2()
        for n, path in enumerate(files, 1):
            key = path.relative_to(root).as_posix()
            client.upload_file(str(path), settings.PRACTICE_FIGURES_BUCKET, key, ExtraArgs={
                'ContentType': mimetypes.guess_type(path.name)[0] or 'application/octet-stream',
                'CacheControl': 'public, max-age=31536000'})
            if n % 50 == 0:
                self.stdout.write(f'{n} of {len(files)}')
        self.stdout.write(self.style.SUCCESS(f'Uploaded {len(files)} files to {settings.PRACTICE_FIGURES_BUCKET}.'))
