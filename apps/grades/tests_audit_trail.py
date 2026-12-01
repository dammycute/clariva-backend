"""Approval changes must be in the activity log (review finding P1-04), without changing a result."""
from django.core.cache import cache
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.audit.models import ActivityLog
from apps.classes.models import Class
from apps.exams.models import Subject
from apps.grades.models import Grade
from apps.schools.models import DEFAULT_COMPONENTS, GradingConfig, School
from apps.students.models import StudentProfile


class ApprovalAuditTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Trail', subdomain='trail', status='active')
        self.principal = self._user('head', 'principal')
        self.cls = Class.objects.create(school=self.school, name='SS1A', year_group='SS1')
        self.maths = Subject.objects.create(school=self.school, name='Maths', year_group='SS1')
        self.grades = []
        for n in range(3):
            pupil = self._user(f'pupil{n}', 'student')
            StudentProfile.objects.create(user=pupil, school=self.school, admission_no=f'T{n}', class_group=self.cls)
            self.grades.append(Grade.objects.create(
                school=self.school, student=pupil, subject=self.maths,
                term='1st Term', academic_year='2025/2026', ca1=10, exam=60,
            ))
        token = RefreshToken.for_user(self.principal).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def _user(self, name, role):
        return User.objects.create_user(
            username=name, email=f'{name}@trail.test', password='Long-enough-1',
            role=role, school=self.school,
        )

    def _do(self, action):
        return self.client.post(f'/api/grades/{action}/', {
            'class_id': str(self.cls.id), 'subject_id': str(self.maths.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')

    def _logged(self):
        return ActivityLog.objects.filter(model_name='Grade', action='update', user=self.principal)

    def test_submit_approve_and_reject_each_leave_one_entry_per_grade(self):
        for action, key, status in (('submit_class', 'submitted', 'submitted'),
                                    ('reject_class', 'rejected', 'rejected'),
                                    ('submit_class', 'submitted', 'submitted'),
                                    ('approve_class', 'approved', 'approved')):
            before = self._logged().count()
            reply = self._do(action)
            self.assertEqual(reply.data[key], 3, reply.data)
            self.assertEqual(self._logged().count() - before, 3, action)
            self.assertEqual(set(Grade.objects.values_list('results_status', flat=True)), {status})

    def test_approval_does_not_rework_totals_or_letters_with_new_settings(self):
        before = list(Grade.objects.order_by('id').values_list('total', 'grade'))
        self._do('submit_class')
        # The school changes its grade boundaries between marking and approval.
        GradingConfig.objects.update_or_create(school=self.school, defaults={
            'components': DEFAULT_COMPONENTS,
            'grade_boundaries': [{'name': 'Z9', 'min_pct': 0}],
        })
        self._do('approve_class')
        self.assertEqual(list(Grade.objects.order_by('id').values_list('total', 'grade')), before)

    def test_saving_a_mark_still_reworks_the_total(self):
        grade = self.grades[0]
        grade.ca1 = 20
        grade.save(update_fields=['ca1'])
        grade.refresh_from_db()
        self.assertEqual(grade.total, 80)

    def test_approving_twice_changes_nothing_more(self):
        self._do('submit_class')
        self._do('approve_class')
        first = list(Grade.objects.order_by('id').values_list('approved_at', flat=True))
        self.assertEqual(self._do('approve_class').data['approved'], 0)
        self.assertEqual(list(Grade.objects.order_by('id').values_list('approved_at', flat=True)), first)
