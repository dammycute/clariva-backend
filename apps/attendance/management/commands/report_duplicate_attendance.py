"""Count students marked more than once for the same day. It never changes anything."""
from django.core.management.base import BaseCommand
from django.db.models import Count

from apps.attendance.models import Attendance


class Command(BaseCommand):
    help = 'Count student-days with more than one attendance record. Reads only.'

    def handle(self, *args, **options):
        doubled = (Attendance.objects.values('student_id', 'date').annotate(n=Count('id'))
                   .filter(n__gt=1).count())
        blank = Attendance.objects.filter(class_group__isnull=True).count()
        self.stdout.write(f'{doubled} student-day(s) have more than one record')
        self.stdout.write(f'{blank} record(s) have no class')
        self.stdout.write('Nothing was changed.')
