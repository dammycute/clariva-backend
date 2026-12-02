"""List exams that break the class rules (plan S13). Changes nothing."""
from django.core.management.base import BaseCommand

from apps.exams.views import exam_rule_problems
from apps.schools.models import School


class Command(BaseCommand):
    help = 'List saved exams whose classes do not take their subject, or that have no subject.'

    def handle(self, *args, **options):
        total = 0
        for school in School.objects.all():
            for row in exam_rule_problems(school):
                total += 1
                self.stdout.write(f"{school.name}: {row['title']} ({row['status']}): {row['problem']}")
        self.stdout.write(f'{total} exam(s) break the rules. Nothing was changed.')
