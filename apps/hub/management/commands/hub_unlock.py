from django.core.management.base import BaseCommand, CommandError

from apps.hub.models import HubPack
from apps.hub.unlock import UnlockError, unlock_exam


class Command(BaseCommand):
    help = ("Hub laptop: open an exam with the principal's code and the exam teacher's code. "
            'With no codes, lists the exams on the hub.')

    def add_arguments(self, parser):
        parser.add_argument('exam', nargs='?', help='Exam id (or the start of it)')
        parser.add_argument('--principal', help="The principal's code")
        parser.add_argument('--teacher', help="The exam teacher's code")

    def handle(self, *args, exam=None, principal=None, teacher=None, **options):
        if not exam:
            for p in HubPack.objects.order_by('start_time'):
                state = 'open' if p.unlocked_at else ('locked' if p.unlock_wrapped else 'no exam teacher picked')
                self.stdout.write(f'{p.exam_id}  {p.title}  ({state})  codes: {p.principal_name} + {p.officer_name}')
            return
        packs = [p for p in HubPack.objects.all() if str(p.exam_id).startswith(exam)]
        if len(packs) != 1:
            raise CommandError('Give the exam id (or enough of its start to match one exam).')
        if not (principal and teacher):
            raise CommandError('Both codes are needed: --principal and --teacher.')
        try:
            pack = unlock_exam(packs[0].exam_id, principal, teacher)
        except UnlockError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS(f'{pack.title} is open. Students can sign in with their exam slips.'))
