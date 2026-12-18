from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.hub.usbfile import FileError, make_file


class Command(BaseCommand):
    help = ('Hub laptop: save every finished attempt to one locked file for a flash drive. A school admin uploads '
            'it in Clarriva (Settings, Exam hubs). Only Clarriva can open it.')

    def add_arguments(self, parser):
        parser.add_argument('--folder', default='.', help='Where to save the file, such as E:\\ for a flash drive.')

    def handle(self, *args, **options):
        try:
            name, text, attempts = make_file()
        except FileError as exc:
            raise CommandError(str(exc))
        path = Path(options['folder']) / name
        path.write_text(text, encoding='utf-8')
        self.stdout.write(f'Saved {attempts} finished attempt{"" if attempts == 1 else "s"} to {path}')
