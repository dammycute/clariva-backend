"""The answer key must not reach a student or a parent, before or after sitting an exam that is not released."""
from django.test import TestCase
from django.urls import get_resolver
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import Exam, Question, Subject
from apps.schools.models import School
from apps.students.models import StudentProfile

KEY = 'ZZKEYANSWER777'
ACCEPTED = 'ZZACCEPTED888'
EXPLAIN = 'ZZEXPLAIN999'


def person(school, name, role):
    return User.objects.create_user(username=name, email=f'{name}@example.test', password='Tst-pass-12345!',
                                    role=role, school=school)


class KeyExposureTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Key School', subdomain='keyschool')
        self.cls = Class.objects.create(school=self.school, name='SS1A', year_group='SS1', arm='A')
        self.teacher = person(self.school, 'keyteacher', 'teacher')
        self.student = person(self.school, 'keystudent', 'student')
        StudentProfile.objects.create(school=self.school, user=self.student, admission_no='K1', class_group=self.cls,
                                      student_status='active')
        self.parent = person(self.school, 'keyparent', 'parent')
        subject = Subject.objects.create(school=self.school, name='Key Maths', year_group='SS1', teacher=self.teacher,
                                         grading_mode='manual')
        self.exam = Exam.objects.create(school=self.school, title='Key Exam', subject=subject, duration_mins=30,
                                        status='published', component='ca1', term='First term',
                                        academic_year='2025/2026', release_mode='on_release')
        self.exam.classes.add(self.cls)
        self.question = Question.objects.create(
            school=self.school, exam=self.exam, body='Name it.', question_type='short_answer', correct_answer=KEY,
            accepted_answers=[ACCEPTED], explanation=EXPLAIN, mark=1)

    def get_all(self, user, paths):
        client = APIClient()
        client.force_authenticate(user)
        seen = {}
        for path in paths:
            res = client.get(path)
            seen[path] = (res.status_code, res.content.decode('utf8', 'ignore'))
        return seen

    def assert_clean(self, user, paths):
        for path, (status, body) in self.get_all(user, paths).items():
            for marker in (KEY, ACCEPTED, EXPLAIN):
                self.assertNotIn(marker, body, f'{user.role} got the key from {path} ({status})')

    def paths(self, session_id=None):
        e, q = self.exam.id, self.question.id
        paths = [f'/api/exams/exams/', f'/api/exams/exams/{e}/', f'/api/exams/exams/{e}/questions/',
                 '/api/exams/questions/', f'/api/exams/questions/{q}/', '/api/exams/sessions/', '/api/results/']
        if session_id:
            paths += [f'/api/exams/sessions/{session_id}/', f'/api/exams/sessions/{session_id}/review/']
        return paths

    def test_before_sitting(self):
        for user in (self.student, self.parent):
            self.assert_clean(user, self.paths())

    def test_during_and_after_sitting_an_unreleased_exam(self):
        client = APIClient()
        client.force_authenticate(self.student)
        started = client.post(f'/api/exams/exams/{self.exam.id}/start/')
        self.assertEqual(started.status_code, 200, started.content)
        self.assertNotIn(KEY, started.content.decode())
        session = started.json()['session_id']
        self.assertNotIn(KEY, client.post(f'/api/exams/sessions/{session}/save/',
                                          {'answers': {str(self.question.id): 'my guess'}}, format='json').content.decode())
        done = client.post(f'/api/exams/sessions/{session}/submit/',
                           {'answers': {str(self.question.id): 'my guess'}}, format='json')
        for marker in (KEY, ACCEPTED, EXPLAIN):
            self.assertNotIn(marker, done.content.decode())
        self.assert_clean(self.student, self.paths(session))
        self.assert_clean(self.parent, self.paths(session))

    def test_every_listing_route_is_clean_for_a_student_and_a_parent(self):
        routes = []

        def walk(patterns, prefix=''):
            for p in patterns:
                if hasattr(p, 'url_patterns'):
                    walk(p.url_patterns, prefix + str(p.pattern))
                else:
                    path = prefix + str(p.pattern)
                    if not any(c in path for c in '<(^$') and path.startswith('api/') and not path.startswith('api/hub/local'):
                        routes.append('/' + path)
        walk(get_resolver().url_patterns)
        for user in (self.student, self.parent):
            self.assert_clean(user, routes)
