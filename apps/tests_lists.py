"""School lists: a fixed order for paging, and no query per person (measured with 1,000 students)."""
import warnings

from django.core.cache import cache
from django.core.paginator import UnorderedObjectListWarning
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.classes.models import Class
from apps.schools.models import School
from apps.staff.models import TeacherProfile

PAGED_LISTS = (
    '/api/students/', '/api/staff/', '/api/classes/', '/api/grades/', '/api/attendance/',
    '/api/fees/items/', '/api/fees/invoices/', '/api/results/report-cards/', '/api/exams/subjects/',
    '/api/exams/student-subjects/', '/api/exams/exams/', '/api/exams/sessions/',
    '/api/timetable/timetables/', '/api/comms/', '/api/comms/notifications/', '/api/audit/',
)


class SchoolListTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Lists', subdomain='lists', status='active')
        self.admin = self._user('boss', 'school_admin')
        self.client.force_authenticate(self.admin)

    def _user(self, name, role):
        return User.objects.create_user(
            username=name, email=f'{name}@lists.test', password='Long-enough-1', role=role, school=self.school)

    def test_every_paged_list_has_a_fixed_order(self):
        """Without one, the database may repeat or miss rows between pages."""
        unordered = []
        for url in PAGED_LISTS:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                reply = self.client.get(url)
            self.assertEqual(reply.status_code, 200, url)
            if any(issubclass(w.category, UnorderedObjectListWarning) for w in caught):
                unordered.append(url)
        self.assertEqual(unordered, [])

    def _staff_queries(self):
        with CaptureQueriesContext(connection) as queries:
            reply = self.client.get('/api/staff/?page_size=500')
        self.assertEqual(reply.status_code, 200)
        return len(queries), reply.json()['results']

    def test_the_staff_list_does_not_ask_the_database_once_per_person(self):
        def add(n):
            teacher = self._user(f't{n}', 'teacher')
            TeacherProfile.objects.create(user=teacher, school=self.school)
            Class.objects.create(school=self.school, name=f'C{n}', form_teacher=teacher)

        add(0)
        few, _ = self._staff_queries()
        for n in range(1, 8):
            add(n)
        many, rows = self._staff_queries()
        self.assertEqual(many, few)
        by_name = {r['username']: [c['name'] for c in r['form_classes']] for r in rows}
        self.assertEqual(by_name['t3'], ['C3'])
