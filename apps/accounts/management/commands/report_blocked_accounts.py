"""Count accounts that still work although the person's status says they should not.

Statuses saved before the rule existed did not switch accounts off. This only reads.

    venv\\Scripts\\python manage.py report_blocked_accounts
"""
from django.core.management.base import BaseCommand

from apps.accounts.access_status import (
    PARENT_BLOCKED, STAFF_BLOCKED, STUDENT_BLOCKED, parent_has_a_child_in_school,
)
from apps.accounts.models import User
from apps.staff.models import StaffProfile, TeacherProfile
from apps.students.models import StudentProfile


class Command(BaseCommand):
    help = 'Count accounts that should be blocked but still work. Changes nothing.'

    def handle(self, *args, **options):
        staff = set()
        for model in (TeacherProfile, StaffProfile):
            for status in STAFF_BLOCKED:
                staff.update(model.objects.filter(status__iexact=status, user__is_active=True)
                             .values_list('user_id', flat=True))
        students = StudentProfile.objects.filter(student_status__in=STUDENT_BLOCKED, user__is_active=True).count()
        gone = User.objects.filter(role='parent', is_active=True,
                                   ward_links__student__student_profile__student_status__in=PARENT_BLOCKED).distinct()
        parents = sum(1 for parent in gone if not parent_has_a_child_in_school(parent))
        self.stdout.write(f'staff marked inactive who can still sign in: {len(staff)}')
        self.stdout.write(f'students with a blocking status who can still sign in: {students}')
        self.stdout.write(f'parents with no child left in school who can still sign in: {parents}')
        self.stdout.write('Nothing was changed.')
