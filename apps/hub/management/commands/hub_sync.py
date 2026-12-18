from django.core.management.base import BaseCommand, CommandError

from apps.hub.agent import SyncBusy, state, sync_all
from apps.hub.client import CloudError


class Command(BaseCommand):
    help = ('Hub laptop: send finished attempts to Clarriva, then download new or changed exam packs. '
            'Packs already started are kept as they are.')

    def handle(self, *args, **options):
        try:
            summary = sync_all()
        except (CloudError, SyncBusy) as exc:
            raise CommandError(str(exc))
        skew = state().clock_skew_seconds
        self.stdout.write(f'Results sent: {summary["sent"]}' + (f' (already in Clarriva: {summary["already_there"]})'
                                                                if summary['already_there'] else ''))
        for row in summary['refused']:
            self.stderr.write(self.style.WARNING(f'Not taken: {row["student"]}, {row["exam"]}: {row["reason"]}'))
        if summary['still_writing']:
            self.stdout.write(f'Still writing: {summary["still_writing"]} (sent at a later sync)')
        if skew is not None and abs(skew) > 120:
            self.stderr.write(self.style.WARNING(
                f'This laptop\'s clock is {abs(skew) // 60} minutes {"ahead of" if skew > 0 else "behind"} '
                'Clarriva. Set the right time: the laptop clock is the exam clock.'))
        for label, key in (('Downloaded', 'downloaded'), ('Up to date', 'unchanged'),
                           ('Kept (already started)', 'kept'), ('Removed', 'removed')):
            for title in summary[key]:
                self.stdout.write(f'{label}: {title}')
        for problem in summary['problems']:
            self.stderr.write(self.style.WARNING(problem))
        if not any(summary[k] for k in ('downloaded', 'unchanged', 'kept', 'removed', 'problems')):
            self.stdout.write('No exams to hold right now.')
