"""Plan S17, platform admin: which schools have stopped part way through setup."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.schools.models import School


def person(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


class SetupOverviewTest(TestCase):
    def setUp(self):
        self.root = person('root@s.test', 'super_admin')
        self.fresh = School.objects.create(name='Fresh School', subdomain='so-fresh')
        self.old = School.objects.create(name='Old School', subdomain='so-old')
        School.objects.filter(pk=self.old.pk).update(created_at=timezone.now() - timedelta(days=20))
        self.api = APIClient()

    def get(self, who):
        self.api.force_authenticate(who)
        return self.api.get('/api/schools/setup-overview/')

    def test_an_old_school_with_little_done_is_stuck_and_listed_first(self):
        rows = self.get(self.root).json()
        names = [r['name'] for r in rows]
        self.assertEqual(names[0], 'Old School')
        old = rows[0]
        self.assertTrue(old['stuck'])
        self.assertLess(old['done'], 8)
        self.assertEqual(old['total'], 10)
        self.assertIsNotNone(old['next_step'])

    def test_a_new_school_is_not_called_stuck_yet(self):
        fresh = [r for r in self.get(self.root).json() if r['name'] == 'Fresh School'][0]
        self.assertFalse(fresh['stuck'])

    def test_progress_follows_real_records(self):
        before = [r for r in self.get(self.root).json() if r['name'] == 'Old School'][0]['done']
        Class.objects.create(school=self.old, name='JSS1A', year_group='JSS1')
        after = [r for r in self.get(self.root).json() if r['name'] == 'Old School'][0]['done']
        self.assertEqual(after, before + 1)

    def test_only_the_platform_admin_may_ask_and_no_personal_details_are_sent(self):
        admin = person('admin@s.test', 'school_admin', self.old)
        self.assertEqual(self.get(admin).status_code, 403)
        teacher = person('t@s.test', 'teacher', self.old)
        self.assertEqual(self.get(teacher).status_code, 403)
        text = self.get(self.root).content.decode()
        self.assertNotIn('admin@s.test', text)
        self.assertNotIn('@', text)
