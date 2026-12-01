from django.db import connection
from django.test import TestCase, override_settings

from apps.accounts.models import StudentAccessCode, User
from apps.base.encryption import hash_value
from apps.schools.models import School
from apps.students.models import StudentProfile


class AccessCodeTests(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Queens College', subdomain='queens')
        student = User.objects.create_user(username='stu', school=self.school, role='student')
        StudentProfile.objects.create(user=student, school=self.school, admission_no='QC/2026/00001')
        StudentAccessCode.objects.create(student=student, code='CLR-ABCD1234')

    def test_code_is_not_readable_in_the_database(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT code, code_hash FROM %s' % StudentAccessCode._meta.db_table)
            stored, fingerprint = cursor.fetchone()
        self.assertNotIn(b'CLR-ABCD1234', bytes(stored))
        self.assertEqual(fingerprint, hash_value('CLR-ABCD1234'))
        self.assertEqual(StudentAccessCode.objects.get().code, 'CLR-ABCD1234')

    def test_fingerprint_depends_on_the_secret_key(self):
        before = hash_value('CLR-ABCD1234')
        with override_settings(LOOKUP_HASH_KEY='another-key'):
            self.assertNotEqual(hash_value('CLR-ABCD1234'), before)
