"""Skip for now (plan 4.0, D19 safe version): an unpaid school reaches its dashboard figures,
and every other address stays locked, including any added later."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.schools.models import School


def client_for(user):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(user).access_token}')
    return c


@override_settings(BILLING_ENFORCE=True)
class UnpaidSchoolAllowListTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='A', subdomain='skip-a', status='pending')
        self.other = School.objects.create(name='B', subdomain='skip-b', status='pending')
        self.admin = User.objects.create_user(username='a@a.test', email='a@a.test', password='pw12345678',
                                              school=self.school, role='school_admin')
        self.teacher = User.objects.create_user(username='t@a.test', email='t@a.test', password='pw12345678',
                                                school=self.school, role='teacher')
        self.api = client_for(self.admin)

    def tearDown(self):
        cache.clear()

    def test_the_dashboard_figures_open_for_the_schools_own_admin(self):
        res = self.api.get(f'/api/schools/{self.school.pk}/analytics/')
        self.assertEqual(res.status_code, 200, res.content)

    def test_another_schools_figures_stay_locked(self):
        res = self.api.get(f'/api/schools/{self.other.pk}/analytics/')
        self.assertEqual(res.status_code, 402)

    def test_only_reading_is_open(self):
        for method in ('post', 'put', 'patch', 'delete'):
            res = getattr(self.api, method)(f'/api/schools/{self.school.pk}/analytics/', {}, format='json')
            self.assertEqual(res.status_code, 402, method)

    def test_running_the_school_stays_locked(self):
        for path in ('/api/students/', '/api/classes/', '/api/staff/', '/api/grades/',
                     '/api/attendance/', '/api/fees/invoices/', '/api/exams/subjects/',
                     '/api/exams/exams/', '/api/timetable/timetables/', '/api/results/report-cards/',
                     '/api/comms/', '/api/audit/', f'/api/schools/{self.school.pk}/grading/'):
            res = self.api.get(path)
            self.assertEqual(res.status_code, 402, path)
            self.assertEqual(res.json()['code'], 'billing_pending', path)

    def test_writes_stay_locked(self):
        for path in ('/api/students/', '/api/classes/', '/api/staff/', '/api/grades/', '/api/fees/items/',
                     '/api/schools/backup/'):
            self.assertEqual(self.api.post(path, {}, format='json').status_code, 402, path)

    def test_a_teacher_of_an_unpaid_school_still_cannot_read_the_figures(self):
        res = client_for(self.teacher).get(f'/api/schools/{self.school.pk}/analytics/')
        self.assertNotEqual(res.status_code, 200)

    def test_once_paid_nothing_changes_for_the_open_address(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.billing.services import invalidate
        self.school.status = 'active'
        self.school.access_until = timezone.localdate() + timedelta(days=90)
        self.school.save()
        invalidate(self.school.pk)
        self.assertEqual(self.api.get(f'/api/schools/{self.school.pk}/analytics/').status_code, 200)
        self.assertEqual(self.api.get('/api/students/').status_code, 200)
