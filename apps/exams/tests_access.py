"""Who may change subjects, and who a student may be signed up with (review findings 1 and 2).

The grade checks trust a subject's `teacher`. If a teacher can make themselves that
teacher, and can link any student to any subject, the grade checks mean nothing.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import StudentSubject, Subject
from apps.schools.models import School
from apps.students.models import StudentProfile


def make_user(email, role, school):
    return User.objects.create_user(
        username=email, email=email, password='x-Strong-pass-1', role=role, school=school,
    )


class AccessTestBase(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='School A', subdomain='access-a')
        self.other = School.objects.create(name='School B', subdomain='access-b')

        self.admin = make_user('admin@a.test', 'school_admin', self.school)
        self.teacher = make_user('teacher@a.test', 'teacher', self.school)
        self.colleague = make_user('teacher2@a.test', 'teacher', self.school)

        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.other_cls = Class.objects.create(school=self.other, name='JSS1A', year_group='JSS1')

        # Names do not clash with the subjects a new school receives by default.
        self.own_subject = Subject.objects.create(
            school=self.school, name='Probe Maths', year_group='JSS1', teacher=self.teacher,
        )
        self.free_subject = Subject.objects.create(
            school=self.school, name='Probe English', year_group='JSS1', teacher=self.colleague,
        )
        self.other_subject = Subject.objects.create(
            school=self.other, name='Probe Maths', year_group='JSS1',
        )

        self.student = make_user('stu@a.test', 'student', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school,
                                      admission_no='A-1', class_group=self.cls)
        self.other_student = make_user('stu@b.test', 'student', self.other)
        StudentProfile.objects.create(user=self.other_student, school=self.other,
                                      admission_no='B-1', class_group=self.other_cls)

        self.client = APIClient()

    def as_user(self, user):
        self.client.force_authenticate(user=user)
        return self.client


class SubjectWriteTest(AccessTestBase):
    """Finding 1: a teacher must not become a subject's teacher to unlock its marks."""

    def test_a_teacher_cannot_make_themselves_a_subjects_teacher(self):
        res = self.as_user(self.teacher).patch(
            f'/api/exams/subjects/{self.free_subject.id}/',
            {'teacher': str(self.teacher.id)}, format='json',
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.free_subject.refresh_from_db()
        self.assertEqual(self.free_subject.teacher_id, self.colleague.id)

    def test_a_teacher_cannot_add_a_subject(self):
        res = self.as_user(self.teacher).post(
            '/api/exams/subjects/', {'name': 'Probe Biology', 'year_group': 'JSS1'}, format='json',
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertFalse(Subject.objects.filter(name='Probe Biology').exists())

    def test_a_teacher_cannot_delete_a_subject(self):
        res = self.as_user(self.teacher).delete(f'/api/exams/subjects/{self.free_subject.id}/')
        self.assertEqual(res.status_code, 403, res.content)
        self.assertTrue(Subject.objects.filter(pk=self.free_subject.pk).exists())

    def test_the_school_admin_can_still_add_and_reassign_subjects(self):
        res = self.as_user(self.admin).post(
            '/api/exams/subjects/', {'name': 'Probe Biology', 'year_group': 'JSS1'}, format='json',
        )
        self.assertEqual(res.status_code, 201, res.content)
        res = self.as_user(self.admin).patch(
            f'/api/exams/subjects/{self.free_subject.id}/',
            {'teacher': str(self.teacher.id)}, format='json',
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.free_subject.refresh_from_db()
        self.assertEqual(self.free_subject.teacher_id, self.teacher.id)


class StudentSubjectWriteTest(AccessTestBase):
    """Finding 2: a sign-up row may only join a student and a subject of the same school."""

    def post(self, student, subject):
        return self.as_user(self.teacher).post(
            '/api/exams/student-subjects/',
            {'student': str(student.id), 'subject': str(subject.id)}, format='json',
        )

    def test_another_schools_student_and_subject_are_refused(self):
        res = self.post(self.other_student, self.other_subject)
        self.assertIn(res.status_code, (400, 403, 404), res.content)
        self.assertFalse(StudentSubject.objects.exists())

    def test_another_schools_student_is_refused(self):
        res = self.post(self.other_student, self.own_subject)
        self.assertIn(res.status_code, (400, 403, 404), res.content)
        self.assertFalse(StudentSubject.objects.exists())

    def test_a_teacher_cannot_link_a_student_to_another_teachers_subject(self):
        res = self.post(self.student, self.free_subject)
        self.assertEqual(res.status_code, 403, res.content)
        self.assertFalse(StudentSubject.objects.exists())

    def test_a_teacher_can_link_a_student_to_their_own_subject(self):
        res = self.post(self.student, self.own_subject)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(StudentSubject.objects.count(), 1)

    def test_the_school_admin_can_link_a_student_in_their_school(self):
        res = self.as_user(self.admin).post(
            '/api/exams/student-subjects/',
            {'student': str(self.student.id), 'subject': str(self.free_subject.id)}, format='json',
        )
        self.assertEqual(res.status_code, 201, res.content)

    def test_a_teacher_cannot_move_a_signup_to_another_schools_student(self):
        row = StudentSubject.objects.create(
            school=self.school, student=self.student, subject=self.own_subject,
        )
        res = self.as_user(self.teacher).patch(
            f'/api/exams/student-subjects/{row.id}/',
            {'student': str(self.other_student.id)}, format='json',
        )
        self.assertIn(res.status_code, (400, 403, 404), res.content)
        row.refresh_from_db()
        self.assertEqual(row.student_id, self.student.id)

    def test_a_teacher_cannot_move_a_signup_to_another_teachers_subject(self):
        row = StudentSubject.objects.create(
            school=self.school, student=self.student, subject=self.own_subject,
        )
        res = self.as_user(self.teacher).patch(
            f'/api/exams/student-subjects/{row.id}/',
            {'subject': str(self.free_subject.id)}, format='json',
        )
        self.assertEqual(res.status_code, 403, res.content)
        row.refresh_from_db()
        self.assertEqual(row.subject_id, self.own_subject.id)

    def test_a_teacher_cannot_delete_another_teachers_signup(self):
        row = StudentSubject.objects.create(
            school=self.school, student=self.student, subject=self.free_subject,
        )
        res = self.as_user(self.teacher).delete(f'/api/exams/student-subjects/{row.id}/')
        self.assertEqual(res.status_code, 403, res.content)
        self.assertTrue(StudentSubject.objects.filter(pk=row.pk).exists())

    def test_the_school_admin_can_still_delete_a_signup(self):
        row = StudentSubject.objects.create(
            school=self.school, student=self.student, subject=self.free_subject,
        )
        res = self.as_user(self.admin).delete(f'/api/exams/student-subjects/{row.id}/')
        self.assertEqual(res.status_code, 204, res.content)
        self.assertFalse(StudentSubject.objects.filter(pk=row.pk).exists())
