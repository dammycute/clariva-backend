"""Making a class's logins in one pass: every login works, old sign-ins stop, and the work stays small.

The query limits are there so the slow version cannot come back unnoticed: a class of 100 was taking over a minute
because every student cost about 21 queries and 2 slow password hashes, one after another.
"""
from django.contrib.auth.hashers import check_password
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.hashing import hash_generated, hash_many
from apps.accounts.models import User
from apps.audit.models import ActivityLog
from apps.audit.signals import batched_activity_log
from apps.classes.models import Class
from apps.schools.models import School
from apps.students.models import StudentProfile

N = 14


class BatchLoginsTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='Queens', subdomain='queens-batch')
        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A')
        self.admin = User.objects.create_user(username='ad', email='ad@x.org', password='x', role='school_admin', school=self.school)
        self.students = []
        for i in range(N):
            user = User.objects.create_user(username=f'tmp{i}', email='', password='x', role='student', school=self.school,
                                            first_name=f'Ada{i}', last_name='Obi')
            user.set_unusable_password()
            user.save()
            StudentProfile.objects.create(user=user, school=self.school, admission_no=f'QC/{i:03d}', class_group=self.cls, student_status='active')
            self.students.append(user)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def _make(self):
        return self.api.post('/api/students/bulk_create_accounts/', {'class_id': str(self.cls.id)}, format='json')

    def _sign_in(self, who, password):
        cache.clear()                       # the sign-in limiter counts attempts per name; these tests make many
        return APIClient().post('/api/auth/student-login/' if who == 'student' else '/api/auth/login/',
                                {'student_id' if who == 'student' else 'email': self.current, 'password': password}, format='json')

    def test_every_student_and_parent_in_the_class_gets_a_login_that_works(self):
        rows = self._make().json()['created']
        self.assertEqual(len(rows), N)
        self.assertEqual(len({r['password'] for r in rows}), N)                 # different for everyone
        for row in rows[:3]:
            self.current = row['admission_no']
            self.assertEqual(self._sign_in('student', row['password']).status_code, 200)
            self.assertEqual(self._sign_in('parent', row['parent_password']).status_code, 200)
            self.assertEqual(self._sign_in('student', row['parent_password']).status_code, 400)   # not each other's

    def test_running_it_again_changes_nothing(self):
        self._make()
        again = self._make().json()['created']
        self.assertEqual(again, [])

    def test_no_made_up_email_and_usernames_do_not_clash(self):
        User.objects.create_user(username='student.qc-003', email='', password='x', role='teacher', school=self.school)
        self._make()
        names = [u.username for u in User.objects.filter(student_profile__class_group=self.cls)]
        self.assertEqual(len(set(names)), N)
        self.assertIn('student.qc-0031', names)                                   # taken name: the next free one
        self.assertEqual({u.email for u in User.objects.filter(role__in=('student', 'parent'))}, {''})

    def test_new_passwords_replace_the_old_ones_and_end_old_sign_ins(self):
        first = {r['admission_no']: r for r in self._make().json()['created']}
        adm = self.students[0].student_profile.admission_no
        self.current = adm
        old = self._sign_in('student', first[adm]['password']).json()
        res = self.api.post('/api/students/regenerate_logins/', {'class_id': str(self.cls.id), 'include_parents': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        fresh = {r['admission_no']: r for r in res.json()['logins']}
        self.assertEqual(len(fresh), N)
        self.assertEqual(self._sign_in('student', first[adm]['password']).status_code, 400)       # old password
        self.assertEqual(self._sign_in('parent', first[adm]['parent_password']).status_code, 401)
        self.assertEqual(self._sign_in('student', fresh[adm]['password']).status_code, 200)       # new ones
        self.assertEqual(self._sign_in('parent', fresh[adm]['parent_password']).status_code, 200)
        # the refresh token from before no longer works
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': old['refresh']}, format='json').status_code, 401)

    def test_a_class_costs_a_few_queries_per_student_not_twenty(self):
        with CaptureQueriesContext(connection) as made:
            self._make()
        with CaptureQueriesContext(connection) as renewed:
            self.api.post('/api/students/regenerate_logins/', {'class_id': str(self.cls.id), 'include_parents': True}, format='json')
        self.assertLess(len(made), 9 * N, f'{len(made)} queries to make logins for {N} students')
        self.assertLess(len(renewed), 7 * N, f'{len(renewed)} queries to renew logins for {N} students')

    def test_the_activity_log_still_records_who_changed_what(self):
        self._make()
        rows = ActivityLog.objects.filter(user=self.admin)
        self.assertTrue(rows.filter(action='create', model_name='User').exists())          # the parent logins
        self.assertTrue(rows.filter(action='update', model_name='User').exists())          # the student logins


class HashingTest(TestCase):

    def test_a_generated_hash_checks_and_keeps_the_order(self):
        hashes = hash_many([f'Pass{i}Word' for i in range(9)])
        self.assertEqual(len(hashes), 9)
        for i, h in enumerate(hashes):
            self.assertTrue(h.startswith('pbkdf2_sha256$'))
            self.assertTrue(check_password(f'Pass{i}Word', h))
            self.assertFalse(check_password('wrong', h))
        self.assertEqual(hash_many([]), [])
        self.assertNotEqual(hash_generated('same'), hash_generated('same'))              # each has its own salt


class BatchedActivityLogTest(TestCase):

    def test_rows_are_written_together_and_dropped_when_the_job_fails(self):
        school = School.objects.create(name='Q', subdomain='q-act')
        admin = User.objects.create_user(username='ad', email='ad@x.org', password='x', role='school_admin', school=school)

        class Req:
            user = admin
            META = {'REMOTE_ADDR': '127.0.0.1'}
        from apps.audit import signals
        signals._thread_local.request = Req()
        signals._thread_local.actor = None
        try:
            ActivityLog.objects.all().delete()
            with CaptureQueriesContext(connection) as q:
                with batched_activity_log():
                    for i in range(5):
                        User.objects.create_user(username=f'n{i}', email='', password='x', role='student', school=school)
            inserts = [x for x in q.captured_queries if x['sql'].startswith('INSERT INTO "audit_activitylog"')]
            self.assertEqual(len(inserts), 1)                                             # one write for five saves
            self.assertEqual(ActivityLog.objects.filter(model_name='User', action='create').count(), 5)

            ActivityLog.objects.all().delete()
            try:
                with batched_activity_log():
                    User.objects.create_user(username='boom', email='', password='x', role='student', school=school)
                    raise RuntimeError('the job failed')
            except RuntimeError:
                pass
            self.assertEqual(ActivityLog.objects.count(), 0)
        finally:
            signals._thread_local.request = None
            signals._thread_local.batch = None
