from django.core.management.base import BaseCommand, CommandError

from apps.hub.client import CloudError, call, pair


class Command(BaseCommand):
    help = 'Hub laptop: pair with the school on Clarriva using the one-time code from the school dashboard.'

    def add_arguments(self, parser):
        parser.add_argument('code', help='The pairing code, such as ABCDE-FGH23')
        parser.add_argument('--cloud', required=True, help='The Clarriva API address, such as https://api.example.com')

    def handle(self, *args, code, cloud, **options):
        try:
            me = pair(cloud, code)
            check = call('GET', '/api/hub/whoami/')
        except CloudError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS(
            f'Paired with {me.school_name} as "{check["hub_name"]}". Signed check passed.'))
