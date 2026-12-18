"""Run the exam hub: the pages and the API on one port, for the school's own Wi-Fi.

This is what "Start Clarriva Hub" runs on the laptop. It brings the hub's database up to date, starts the
automatic sync with Clarriva, prints the addresses students type, and serves until the window is closed.
Uses waitress, a server made to run on Windows; `runserver` is only for development.
"""
import os

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from apps.hub.network import addresses, firewall_allowed, wifi_name


class Command(BaseCommand):
    help = 'Run the exam hub for the school Wi-Fi (pages, API and automatic sync).'

    def clock(self, me):
        """The laptop clock is the exam clock: compare it with Clarriva's, or show it plainly when offline."""
        from django.utils import timezone
        from apps.hub.agent import CLOCK_WARN_SECONDS, check_clock
        from apps.hub.client import CloudError

        now = timezone.localtime().strftime('%a %d %b %Y, %H:%M')
        if me:
            try:
                skew = check_clock()
            except CloudError:
                skew = None
            if skew is not None and abs(skew) <= CLOCK_WARN_SECONDS:
                self.stdout.write(f'Laptop clock: {now}, matches Clarriva.')
                return
            if skew is not None:
                way = 'ahead of' if skew > 0 else 'behind'
                self.stdout.write(self.style.WARNING(
                    f'Laptop clock: {now}, {round(abs(skew) / 60)} minutes {way} Clarriva. The laptop clock is the '
                    'exam clock: set the right date and time in Windows before the exam.'))
                return
        why = 'no internet' if me else 'not paired yet'
        self.stdout.write(self.style.WARNING(
            f'Laptop clock: {now}. Could not check it with Clarriva ({why}). Check it against a phone: '
            'the laptop clock is the exam clock.'))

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
        self.stdout.write(f'School: {me.school_name}' if me else self.style.WARNING(
            f'Not paired with a school yet. On this laptop open http://localhost:{port}/invigilator/pair/ '
            'and type the pairing code from Clarriva (Settings, Exam hubs).'))
        found = addresses()
        if found:
            self.stdout.write('Students type one of these in their browser:')
            for addr in found:
                self.stdout.write(f'    http://{addr}:{port}' if port != 80 else f'    http://{addr}')
        else:
            self.stdout.write('No Wi-Fi network found. Join the exam Wi-Fi, then start the hub again.')
        if found and wifi_name():
            self.stdout.write(f'Wi-Fi: {wifi_name()}')
        if firewall_allowed() is False:
            self.stdout.write(self.style.WARNING(
                'Windows Firewall may block students. Run "Allow Clarriva Hub through the firewall" once.'))
        self.clock(me)
        self.stdout.write(f'Invigilator screen on this laptop: http://localhost:{port}/invigilator/')
        self.stdout.write('To stop the hub, close this window.')
        start_auto_sync(force=True)

        from django.core.wsgi import get_wsgi_application
        try:
            serve(get_wsgi_application(), host='0.0.0.0', port=port, threads=threads, ident='Clarriva Hub')
        finally:
            if pid_file and os.path.exists(pid_file):
                os.remove(pid_file)
