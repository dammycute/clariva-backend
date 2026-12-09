"""Load past question files into the shared bank. The files are kept outside git (sch/question-bank).

    python manage.py import_bank ../question-bank/questions/waec/mathematics/*.json
    python manage.py import_bank ../question-bank/questions          (every .json under a folder)
"""
from pathlib import Path

from django.core.management.base import BaseCommand

from apps.practice.importer import import_file


class Command(BaseCommand):
    help = 'Load past question JSON files into the shared practice bank.'

    def add_arguments(self, parser):
        parser.add_argument('paths', nargs='+')

    def handle(self, *args, paths, **options):
        files = []
        for p in map(Path, paths):
            files += sorted(p.rglob('*.json')) if p.is_dir() else [p]
        totals = {'created': 0, 'updated': 0, 'published': 0, 'held': 0}
        for path in files:
            report = import_file(path)
            for key in ('created', 'updated', 'published'):
                totals[key] += report[key]
            totals['held'] += len(report['held'])
            self.stdout.write(f'{path.name}: {report["published"]} published, {len(report["held"])} held')
            for number, problem in report['held']:
                self.stdout.write(f'  Q{number}: {problem}')
        self.stdout.write(self.style.SUCCESS(
            f'{len(files)} files. {totals["created"]} new, {totals["updated"]} updated, '
            f'{totals["published"]} published, {totals["held"]} held back.'))
