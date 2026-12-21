"""One school can never read, change or delete another school's records, even knowing the ids."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import Exam, Question, Subject
from apps.schools.models import School
from apps.students.models import StudentProfile


def person(school, name, role):
    return User.objects.create_user(username=name, email=f'{name}@example.test', password='Tst-pass-12345!',
                                    role=role, school=school, first_name=name)


class CrossSchoolRecordsTest(TestCase):
    def setUp(self):
        self.a = School.objects.create(name='Cross A', subdomain='crossa')
        self.b = School.objects.create(name='Cross B', subdomain='crossb')
        self.admin_a = person(self.a, 'crossadmina', 'school_admin')
        self.teacher_a = person(self.a, 'crossteachera', 'teacher')
        self.student_a = person(self.a, 'crossstudenta', 'student')
        cls_a = Class.objects.create(school=self.a, name='A1', year_group='SS1', arm='A')
        StudentProfile.objects.create(school=self.a, user=self.student_a, admission_no='XA1', class_group=cls_a,
                                      student_status='active')

        self.cls_b = Class.objects.create(school=self.b, name='B1', year_group='SS1', arm='A')
        self.teacher_b = person(self.b, 'crossteacherb', 'teacher')
        self.student_b = person(self.b, 'crossstudentb', 'student')
        self.profile_b = StudentProfile.objects.create(school=self.b, user=self.student_b, admission_no='XB1',
                                                       class_group=self.cls_b, student_status='active')
        self.subject_b = Subject.objects.create(school=self.b, name='Cross Maths', year_group='SS1',
                                                teacher=self.teacher_b, grading_mode='manual')
        self.exam_b = Exam.objects.create(school=self.b, title='Cross B Exam', subject=self.subject_b, duration_mins=20,
                                          status='published', component='ca1', term='First term',
                                          academic_year='2025/2026')
        self.exam_b.classes.add(self.cls_b)
        self.question_b = Question.objects.create(school=self.b, exam=self.exam_b, body='Q?',
                                                  question_type='short_answer', correct_answer='x')

    def records(self):
        return {
            'class': f'/api/classes/{self.cls_b.id}/',
            'subject': f'/api/exams/subjects/{self.subject_b.id}/',
            'exam': f'/api/exams/exams/{self.exam_b.id}/',
            'exam questions': f'/api/exams/exams/{self.exam_b.id}/questions/',
            'question': f'/api/exams/questions/{self.question_b.id}/',
            'student': f'/api/students/{self.student_b.id}/',
            'school': f'/api/schools/{self.b.id}/',
        }

    def test_school_a_cannot_read_school_b_records(self):
        for user in (self.admin_a, self.teacher_a, self.student_a):
            client = APIClient()
            client.force_authenticate(user)
            for name, path in self.records().items():
                res = client.get(path)
                self.assertIn(res.status_code, (403, 404), f'{user.role} read B {name}: {res.status_code}')
                self.assertNotIn('Cross B', res.content.decode('utf8', 'ignore'), f'{user.role} saw B text in {name}')

    def test_school_a_cannot_change_or_delete_school_b_records(self):
        client = APIClient()
        client.force_authenticate(self.admin_a)
        for name, path in self.records().items():
            if name == 'exam questions':
                continue
            patch = client.patch(path, {'name': 'hacked', 'title': 'hacked', 'body': 'hacked'}, format='json')
            self.assertIn(patch.status_code, (403, 404, 405), f'admin A changed B {name}: {patch.status_code}')
            delete = client.delete(path)
            self.assertIn(delete.status_code, (403, 404, 405), f'admin A deleted B {name}: {delete.status_code}')
        self.exam_b.refresh_from_db()
        self.assertEqual(self.exam_b.title, 'Cross B Exam')
        self.assertTrue(Question.objects.filter(pk=self.question_b.pk).exists())
        self.assertTrue(Class.objects.filter(pk=self.cls_b.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.student_b.pk).exists())
        self.assertTrue(School.objects.filter(pk=self.b.pk).exists())

    def test_a_student_of_school_a_cannot_start_school_bs_exam(self):
        client = APIClient()
        client.force_authenticate(self.student_a)
        res = client.post(f'/api/exams/exams/{self.exam_b.id}/start/')
        self.assertIn(res.status_code, (403, 404))

    def test_school_a_cannot_point_its_own_records_at_school_b(self):
        client = APIClient()
        client.force_authenticate(self.admin_a)
        res = client.post('/api/exams/exams/', {'title': 'Sneaky', 'duration_mins': 10, 'class_group': str(self.cls_b.id),
                                                 'subject': str(self.subject_b.id)}, format='json')
        if res.status_code < 300:
            made = Exam.objects.get(pk=res.json()['id'])
            self.assertEqual(made.school_id, self.a.id)
            self.assertNotEqual(made.subject_id, self.subject_b.id, 'an exam of A was linked to B subject')
            self.assertNotEqual(made.class_group_id, self.cls_b.id, 'an exam of A was linked to B class')
