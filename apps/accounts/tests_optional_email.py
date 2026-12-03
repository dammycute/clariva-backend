"""A student or parent needs no email: the admission number signs them in, and an email can be added later."""
import importlib

from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.guardian.models import GuardianStudent
from apps.schools.models import School
from apps.students.logins import give_login
from apps.students.models import StudentProfile
from apps.students.serializers import parent_login, student_credentials


class NoMadeUpEmailTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens', subdomain='queens-noemail')
        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A')

    def _student(self, username='s1', adm='QC/001', email=''):
        user = User.objects.create_user(username=username, email=email, password='x', role='student', school=self.school,
                                        first_name='Ada', last_name='Obi')
        StudentProfile.objects.create(user=user, school=self.school, admission_no=adm, class_group=self.cls, student_status='active')
        return user

    def test_credentials_and_parent_logins_have_no_email(self):
        self.assertEqual(student_credentials(self.school, 'QC/009')[1], '')
        student = self._student()
        password = parent_login(student)
        self.assertTrue(password)
        parent = GuardianStudent.objects.get(student=student).guardian
        self.assertEqual(parent.email, '')

    def test_a_new_login_leaves_a_real_email_the_student_added(self):
        student = self._student(email='ada@example.com')
        student.set_unusable_password(); student.save()
        details = give_login(student)
        student.refresh_from_db()
        self.assertEqual((student.email, details['email']), ('ada@example.com', 'ada@example.com'))

    def test_an_empty_email_never_signs_anyone_in(self):
        self._student('a', 'QC/001'); self._student('b', 'QC/002')
        res = APIClient().post('/api/auth/login/', {'email': ' ', 'password': 'x'}, format='json')
        self.assertIn(res.status_code, (400, 401))
        from apps.accounts.auth_backends import EmailAuthBackend
        self.assertIsNone(EmailAuthBackend().authenticate(None, username='', password='x'))


class AddAnEmailTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens', subdomain='queens-addemail')
        self.student = User.objects.create_user(username='st', email='', password='x', role='student', school=self.school)
        self.parent = User.objects.create_user(username='pa', email='', password='x', role='parent', school=self.school)
        self.teacher = User.objects.create_user(username='t', email='t@school.org', password='x', role='teacher', school=self.school)
        self.other = User.objects.create_user(username='o', email='taken@example.com', password='x', role='teacher', school=self.school)

    def _set(self, user, email):
        client = APIClient(); client.force_authenticate(user)
        return client.post('/api/auth/email/set/', {'email': email}, format='json')

    def test_a_student_and_a_parent_can_add_an_email_and_it_starts_unconfirmed(self):
        for user, typed, saved in ((self.student, 'Me@Example.com', 'me@example.com'), (self.parent, 'Mum@Example.com', 'mum@example.com')):
            res = self._set(user, typed)
            self.assertEqual(res.status_code, 200, res.content)
            user.refresh_from_db()
            self.assertEqual((user.email, user.email_verified_at), (saved, None))

    def test_changing_it_unconfirms_it_and_it_can_be_removed(self):
        User.objects.filter(pk=self.student.pk).update(email='old@example.com', email_verified_at='2026-01-01T00:00:00Z')
        self._set(self.student, 'new@example.com')
        self.student.refresh_from_db()
        self.assertIsNone(self.student.email_verified_at)
        self._set(self.student, '')
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, '')

    def test_it_refuses_a_bad_address_a_made_up_one_and_one_someone_else_has(self):
        for bad in ('not-an-email', 'ada@queens.clarriva.com', 'TAKEN@example.com'):
            self.assertEqual(self._set(self.student, bad).status_code, 400, bad)
        self.student.refresh_from_db()
        self.assertEqual(self.student.email, '')

    def test_staff_cannot_change_their_email_this_way(self):
        self.assertEqual(self._set(self.teacher, 'other@example.com').status_code, 403)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.email, 't@school.org')

    def test_it_needs_a_signed_in_user(self):
        self.assertIn(APIClient().post('/api/auth/email/set/', {'email': 'a@example.com'}, format='json').status_code, (401, 403))


class ClearMadeUpEmailsMigrationTest(TestCase):

    def test_only_made_up_family_addresses_are_cleared(self):
        school = School.objects.create(name='Queens', subdomain='queens-mig')
        make = lambda u, email, role, **kw: User.objects.create_user(username=u, email=email, password='x', role=role, school=school, **kw)
        made_up_student = make('a', 'qc-001@queens-mig.clarriva.com', 'student')
        made_up_parent = make('b', 'parent.qc-001@queens-mig.clarriva.com', 'parent')
        real_student = make('c', 'ada@gmail.com', 'student')
        confirmed = make('d', 'confirmed@queens-mig.clarriva.com', 'student', email_verified_at='2026-01-01T00:00:00Z')
        staff = make('e', 'teacher@queens-mig.clarriva.com', 'teacher')
        migration = importlib.import_module('apps.accounts.migrations.0014_blank_made_up_family_emails')
        migration.blank_made_up_emails(django_apps, None)
        emails = {u.username: u.email for u in User.objects.filter(school=school)}
        self.assertEqual(emails, {'a': '', 'b': '', 'c': 'ada@gmail.com', 'd': 'confirmed@queens-mig.clarriva.com',
                                  'e': 'teacher@queens-mig.clarriva.com'})
