"""Saving a whole class's marks (review finding P1-01).

The screens used to send one to three requests per student, and a signed-in account was
allowed 60 a minute, so a class of 60 could not be saved.
"""
from django.core.cache import cache
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.audit.models import ActivityLog
from apps.classes.models import Class
from apps.exams.models import StudentSubject, Subject
from apps.grades.models import Grade
from apps.schools.models import School
from apps.students.models import StudentProfile

URL = '/api/grades/save_class/'
TERM, YEAR = '1st Term', '2025/2026'


class BulkGradeSaveTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Bulk', subdomain='bulk', status='active')
        self.other_school = School.objects.create(name='Other', subdomain='bulk-other', status='active')
        self.teacher = self._user('teacher', 'teacher')
        self.stranger = self._user('stranger', 'teacher')
        self.cls = Class.objects.create(school=self.school, name='SS1A', year_group='SS1')
        self.maths = Subject.objects.create(school=self.school, name='Maths', year_group='SS1', teacher=self.teacher)
        self.students = [self._student(f'pupil{n}') for n in range(3)]

    def _user(self, name, role, school=None):
        return User.objects.create_user(
            username=name, email=f'{name}@bulk.test', password='Long-enough-1', role=role,
            school=school or self.school, first_name=name,
        )

    def _student(self, name, school=None):
        user = self._user(name, 'student', school)
        StudentProfile.objects.create(
            user=user, school=school or self.school, admission_no=name,
            class_group=None if school else self.cls,
        )
        return user

    def _save(self, rows, user=None, **extra):
        self.client.force_authenticate(user or self.teacher)
        body = {'subject': str(self.maths.id), 'term': TERM, 'academic_year': YEAR, 'rows': rows, **extra}
        return self.client.post(URL, body, format='json')

    def _rows(self, **marks):
        return [{'student': str(s.id), **marks} for s in self.students]

    def test_a_class_of_sixty_saves_in_one_request(self):
        self.students += [self._student(f'extra{n}') for n in range(57)]
        reply = self._save(self._rows(ca1=7, exam=40))
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(reply.data, {'created': 60, 'updated': 0, 'unchanged': 0, 'skipped': 0})
        self.assertEqual(Grade.objects.filter(total=47).count(), 60)
        self.assertEqual(StudentSubject.objects.filter(subject=self.maths).count(), 60)

    def test_sending_twice_changes_nothing_and_updates_are_counted(self):
        self._save(self._rows(ca1=7))
        again = self._save(self._rows(ca1=7))
        self.assertEqual(again.data, {'created': 0, 'updated': 0, 'unchanged': 3, 'skipped': 0})
        self.assertEqual(StudentSubject.objects.count(), 3)
        rows = self._rows(ca1=7)
        rows[0]['ca1'] = 9
        changed = self._save(rows)
        self.assertEqual(changed.data, {'created': 0, 'updated': 1, 'unchanged': 2, 'skipped': 0})

    def test_a_student_with_no_marks_gets_no_grade(self):
        rows = self._rows()
        rows[0]['ca1'] = 5
        rows[1]['ca1'] = None
        reply = self._save(rows)
        self.assertEqual(reply.data, {'created': 1, 'updated': 0, 'unchanged': 0, 'skipped': 2})
        self.assertEqual(Grade.objects.count(), 1)

    def test_one_bad_row_saves_nothing_and_every_bad_row_is_named(self):
        rows = self._rows(ca1=5)
        rows[0]['ca1'] = 500
        rows[2]['ca1'] = -1
        reply = self._save(rows)
        self.assertEqual(reply.status_code, 400, reply.data)
        self.assertEqual(set(reply.data['rows']), {str(self.students[0].id), str(self.students[2].id)})
        self.assertIn('more than', reply.data['rows'][str(self.students[0].id)])
        self.assertEqual(Grade.objects.count(), 0)
        self.assertEqual(StudentSubject.objects.count(), 0)

    def test_approved_marks_cannot_be_changed_but_may_be_resent_unchanged(self):
        self._save(self._rows(ca1=5))
        Grade.objects.filter(student=self.students[0]).update(results_status='approved')
        same = self._save(self._rows(ca1=5))
        self.assertEqual(same.status_code, 200, same.data)
        rows = self._rows(ca1=6)
        reply = self._save(rows)
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(list(reply.data['rows']), [str(self.students[0].id)])
        self.assertEqual(sorted(Grade.objects.values_list('ca1', flat=True)), [5, 5, 5])

    def test_who_may_save(self):
        self.assertEqual(self._save(self._rows(ca1=5), user=self.stranger).status_code, 400)
        self.assertEqual(self._save(self._rows(ca1=5), user=self.students[0]).status_code, 403)
        for role in ('bursary', 'parent'):
            self.assertEqual(self._save(self._rows(ca1=5), user=self._user(role, role)).status_code, 403)
        other_admin = self._user('away', 'school_admin', self.other_school)
        self.assertEqual(self._save(self._rows(ca1=5), user=other_admin).status_code, 400)
        self.assertEqual(Grade.objects.count(), 0)
        admin = self._user('boss', 'school_admin')
        self.assertEqual(self._save(self._rows(ca1=5), user=admin).status_code, 200)

    def test_a_student_from_another_school_blocks_the_save(self):
        outsider = self._student('outsider', self.other_school)
        reply = self._save(self._rows(ca1=5) + [{'student': str(outsider.id), 'ca1': 5}])
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(Grade.objects.count(), 0)

    def test_odd_requests_are_refused(self):
        first = str(self.students[0].id)
        for rows in (None, [], 'x', [1], [{'ca1': 1}], [{'student': first}, {'student': first}],
                     [{'student': 'not-an-id', 'ca1': 1}], [{'student': first, 'total': 99}],
                     [{'student': first, 'ca1': 1}] * 501):
            reply = self._save(rows)
            self.assertEqual(reply.status_code, 400, rows)
        self.assertEqual(self._save(self._rows(ca1=1), subject='nonsense').status_code, 400)
        self.assertEqual(self._save(self._rows(ca1=1), term='').status_code, 400)
        self.assertEqual(Grade.objects.count(), 0)

    def test_saved_marks_are_in_the_activity_log(self):
        self.client.force_login(self.teacher)      # the audit signal reads the request's user
        from rest_framework_simplejwt.tokens import RefreshToken
        token = RefreshToken.for_user(self.teacher).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.client.post(URL, {'subject': str(self.maths.id), 'term': TERM, 'academic_year': YEAR,
                               'rows': self._rows(ca1=2)}, format='json')
        self.assertEqual(ActivityLog.objects.filter(model_name='Grade', action='create').count(), 3)


class SignedInLimitTests(APITestCase):
    def setUp(self):
        cache.clear()
        school = School.objects.create(name='Limit', subdomain='bulk-limit', status='active')
        self.user = User.objects.create_user(
            username='busy', email='busy@bulk.test', password='Long-enough-1',
            role='school_admin', school=school,
        )

    def test_a_busy_person_is_not_stopped_but_a_flood_is(self):
        self.client.force_authenticate(self.user)
        codes = [self.client.get('/api/classes/').status_code for _ in range(301)]
        self.assertEqual(set(codes[:300]), {200})
        self.assertEqual(codes[300], 429)
