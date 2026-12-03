"""A typo in an imported student can be corrected afterwards, including the admission number and the status."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.schools.models import School
from apps.students.models import StudentProfile


class EditAfterImportTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens', subdomain='queens-edit')
        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A')
        self.admin = User.objects.create_user(username='ad', email='ad@x.org', password='x', role='school_admin', school=self.school)
        self.user = User.objects.create_user(username='student.qc-001', email='', password='Tmp-Pass-12345', role='student',
                                             school=self.school, first_name='Ada', last_name='Obi')
        StudentProfile.objects.create(user=self.user, school=self.school, admission_no='QC/001', class_group=self.cls)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def test_a_wrong_admission_number_can_be_corrected_and_the_new_one_signs_in(self):
        res = self.api.patch(f'/api/students/{self.user.id}/', {'admission_no': 'QC/010'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(StudentProfile.objects.get(user=self.user).admission_no, 'QC/010')
        cache.clear()
        ok = APIClient().post('/api/auth/student-login/', {'student_id': 'QC/010', 'password': 'Tmp-Pass-12345'}, format='json')
        self.assertEqual(ok.status_code, 200, ok.content)
        cache.clear()
        old = APIClient().post('/api/auth/student-login/', {'student_id': 'QC/001', 'password': 'Tmp-Pass-12345'}, format='json')
        self.assertEqual(old.status_code, 400)

    def test_an_admission_number_already_in_use_is_refused(self):
        other = User.objects.create_user(username='student.qc-002', email='', password='x', role='student', school=self.school)
        StudentProfile.objects.create(user=other, school=self.school, admission_no='QC/002', class_group=self.cls)
        res = self.api.patch(f'/api/students/{self.user.id}/', {'admission_no': 'QC/002'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('admission_no', res.json())

    def test_the_names_and_status_can_be_changed_too(self):
        res = self.api.patch(f'/api/students/{self.user.id}/',
                             {'first_name': 'Adaeze', 'last_name': 'Obi-Eze', 'student_status': 'transferred'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.last_name), ('Adaeze', 'Obi-Eze'))
        self.assertEqual(StudentProfile.objects.get(user=self.user).student_status, 'transferred')
