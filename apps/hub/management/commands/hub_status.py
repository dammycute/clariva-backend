from django.core.management.base import BaseCommand, CommandError

from apps.hub.client import CloudError, call, identity


class Command(BaseCommand):
    help = 'Hub laptop: show which school this hub belongs to and check the cloud still accepts it.'

    def handle(self, *args, **options):
        me = identity()
        if me is None:
            raise CommandError('This laptop is not paired yet. Run hub_pair with the code from the school dashboard.')
        self.stdout.write(f'Hub {me.hub_id} of {me.school_name}, cloud {me.cloud_url}')
        try:
            check = call('GET', '/api/hub/whoami/')
        except CloudError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS(f'Cloud accepts this hub ("{check["hub_name"]}"). '
                                             f'Cloud time {check["server_time"]}.'))
