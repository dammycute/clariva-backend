"""Count grade rows that look empty. This command never changes or deletes a row."""
from django.core.management.base import BaseCommand
from apps.grades.models import Grade


class Command(BaseCommand):
    help = 'Count grade rows with no marks, old scores data or a total that does not match.'

    def handle(self, *args, **options):
        rows = Grade.objects.values(
            'id', 'ca1', 'ca2', 'assignment', 'exam', 'total', 'scores'
        )

        no_marks = 0
        zero_like = 0
        legacy = 0
        mismatched = 0

        for row in rows.iterator():
            marks = [row[field] for field in ('ca1', 'ca2', 'assignment', 'exam')]
            entered = [mark for mark in marks if mark is not None]
            if not entered:
                no_marks += 1
                if row['total'] is not None:
                    zero_like += 1
            else:
                expected = sum(entered)
                if row['total'] is None or row['total'] != expected:
                    mismatched += 1
            if row['scores']:
                legacy += 1

        self.stdout.write(f'{no_marks} grade row(s) have no marks')
        self.stdout.write(f'{zero_like} of those are stored with a total instead of blank')
        self.stdout.write(f'{mismatched} grade row(s) have a total that does not match their marks')
        self.stdout.write(f'{legacy} grade row(s) still carry the old scores object')
        self.stdout.write('Nothing was changed. Lost marks cannot be guessed.')
