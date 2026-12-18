"""Run the exam hub: the pages and the API on one port, for the school's own Wi-Fi.

This is what "Start Clarriva Hub" runs on the laptop. It brings the hub's database up to date, starts the
automatic sync with Clarriva, prints the addresses students type, and serves until the window is closed.
Uses waitress, a server made to run on Windows; `runserver` is only for development.
"""
import os
import socket

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


def addresses():
    """The laptop's own IPv4 addresses that other devices on the Wi-Fi could reach."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:                                    # the address used to reach other networks, when there is one
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(('10.255.255.255', 1))           # no packet is sent
        found.add(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    return sorted(a for a in found if not a.startswith(('127.', '169.254.')))


class Command(BaseCommand):
    help = 'Run the exam hub for the school Wi-Fi (pages, API and automatic sync).'

    def add_arguments(self, parser):
        parser.add_argument('--port', type=int, default=int(os.environ.get('HUB_PORT', '8000')))
        parser.add_argument('--threads', type=int, default=16)
        parser.add_argument('--pid-file', default=os.environ.get('HUB_PID_FILE', ''))

    def handle(self, *args, port, threads, pid_file, **options):
        if not getattr(settings, 'HUB_MODE', False):
            raise CommandError('This runs only on an exam hub (HUB_MODE=true).')
        try:
            from waitress import serve
        except ImportError:
            raise CommandError('The hub server is missing. Install the hub requirements (requirements-hub.txt).')
        from apps.hub.agent import start_auto_sync
        from apps.hub.models import HubIdentity

        call_command('migrate', interactive=False, verbosity=0)
        me = HubIdentity.objects.first()
        if pid_file:
            with open(pid_file, 'w') as fh:
                fh.write(str(os.getpid()))
        self.stdout.write(self.style.SUCCESS('Clarriva Hub is running. Keep this window open during exams.'))
        self.stdout.write(f'School: {me.school_name}' if me else
                          'Not paired with a school yet: pair it with the code from Clarriva first.')
        found = addresses()
        if found:
            self.stdout.write('Students type one of these in their browser:')
            for addr in found:
                self.stdout.write(f'    http://{addr}:{port}' if port != 80 else f'    http://{addr}')
        else:
            self.stdout.write('No Wi-Fi network found. Join the exam Wi-Fi, then start the hub again.')
        self.stdout.write(f'Invigilator screen on this laptop: http://localhost:{port}/invigilator/')
        self.stdout.write('To stop the hub, close this window.')
        start_auto_sync(force=True)

        from django.core.wsgi import get_wsgi_application
        try:
            serve(get_wsgi_application(), host='0.0.0.0', port=port, threads=threads, ident='Clarriva Hub')
        finally:
            if pid_file and os.path.exists(pid_file):
                os.remove(pid_file)
