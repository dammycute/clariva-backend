"""P0-10: who may read what (owner rule R4). One table, checked for every role.

When you add a school address, add a line here.
"""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.comms.models import Notification
from apps.exams.models import Exam, Question, ReportCard, StudentSubject, Subject, TimeTable
from apps.schools.models import School
from apps.students.models import StudentProfile

ADMINS = ('school_admin', 'admin_officer', 'principal')
EVERYONE = ADMINS + ('teacher', 'bursary', 'student')

# address -> roles that may read it. Everyone else gets 403.
MAY_READ = {
    '/api/staff/': ADMINS,
    '/api/schools/{school}/analytics/': ADMINS,
    '/api/audit/': ADMINS,
    '/api/grades/': ADMINS + ('teacher', 'student'),
    '/api/attendance/': ADMINS + ('teacher', 'student'),
    '/api/exams/sessions/': ADMINS + ('teacher', 'student'),
    '/api/exams/student-subjects/': ADMINS + ('teacher', 'student'),
    '/api/results/report-cards/': ADMINS + ('student',),
    '/api/students/': ADMINS + ('teacher', 'bursary', 'student'),
    '/api/classes/': EVERYONE,
    '/api/exams/subjects/': EVERYONE,
    '/api/timetable/timetables/': EVERYONE,
    '/api/comms/': EVERYONE,
}


def user(name, role, school):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password='x-Strong-pass-1',
                                    role=role, school=school)


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Matrix', subdomain='matrix-a', proprietor_phone='08000000009',
                                            proprietor_name='Owner Person', paid_blocks=3)
        self.people = {role: user(role, role, self.school) for role in EVERYONE}
        self.cls = Class.objects.create(school=self.school, name='M1', year_group='JSS1',
                                        form_teacher=self.people['teacher'])
        self.student = self.people['student']
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='M-1', class_group=self.cls)
        self.mate = user('mate', 'student', self.school)
        StudentProfile.objects.create(user=self.mate, school=self.school, admission_no='M-2', class_group=self.cls)
        self.subject = Subject.objects.create(school=self.school, name='Probe M', year_group='JSS1',
                                              teacher=self.people['teacher'])

    def get(self, role, path):
        cache.clear()
        client = APIClient()
        client.force_authenticate(self.people[role])
        return client.get(path.format(school=self.school.id))

    def rows(self, role, path):
        res = self.get(role, path)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        return body if isinstance(body, list) else body['results']


class ReadTableTest(Base):
    def test_every_role_against_every_address(self):
        for path, allowed in MAY_READ.items():
            for role in EVERYONE:
                with self.subTest(path=path, role=role):
                    self.assertEqual(self.get(role, path).status_code, 200 if role in allowed else 403)


class OnlyYourOwnTest(Base):
    def test_a_student_sees_only_their_own_released_report_cards(self):
        for who in (self.student, self.mate):
            ReportCard.objects.create(school=self.school, student=who, term='1st Term',
                                      academic_year='2025/2026', grades=[], average=Decimal('50'), is_released=True)
        rows = self.rows('student', '/api/results/report-cards/')
        self.assertEqual([r['student'] for r in rows], [str(self.student.id)])
        other = ReportCard.objects.get(student=self.mate)
        self.assertEqual(self.get('student', f'/api/results/report-cards/{other.id}/').status_code, 404)
        asked = self.rows('student', f'/api/results/report-cards/?student_id={self.mate.id}')
        self.assertEqual(asked, [])

    def test_a_student_sees_only_their_own_subject_choices(self):
        for who in (self.student, self.mate):
            StudentSubject.objects.create(school=self.school, student=who, subject=self.subject)
        rows = self.rows('student', '/api/exams/student-subjects/')
        self.assertEqual([r['student'] for r in rows], [str(self.student.id)])

    def test_alerts_are_private_except_for_school_leaders(self):
        for who in (self.student, self.mate, self.people['teacher']):
            Notification.objects.create(school=self.school, recipient=who, notif_type='system',
                                        title=who.username, message='m')
        for role in ('teacher', 'student'):
            self.assertEqual([r['title'] for r in self.rows(role, '/api/comms/notifications/')], [role])
        self.assertEqual(self.rows('bursary', '/api/comms/notifications/'), [])
        self.assertEqual(len(self.rows('school_admin', '/api/comms/notifications/')), 3)

    def test_unpublished_timetables_are_for_school_leaders(self):
        TimeTable.objects.create(school=self.school, class_group=self.cls, term='1st Term',
                                 academic_year='2025/2026', is_published=False)
        for role in ('student', 'teacher', 'bursary'):
            with self.subTest(role=role):
                self.assertEqual(self.rows(role, '/api/timetable/timetables/'), [])
        self.assertEqual(len(self.rows('principal', '/api/timetable/timetables/')), 1)

    def test_answer_keys_reach_only_people_who_manage_the_exam(self):
        exam = Exam.objects.create(school=self.school, title='E', subject=self.subject, duration_mins=10)
        Question.objects.create(school=self.school, exam=exam, body='q', question_type='short_answer',
                                correct_answer='SECRET-ANSWER')
        for role in ADMINS + ('teacher',):
            self.assertIn('SECRET-ANSWER', str(self.get(role, '/api/exams/questions/').json()), role)
        for role in ('bursary', 'student'):
            with self.subTest(role=role):
                self.assertNotIn('SECRET-ANSWER', str(self.get(role, '/api/exams/questions/').json()))
        self.assertEqual(self.rows('bursary', '/api/exams/exams/'), [])

    def test_the_school_record_hides_owner_and_billing_details(self):
        hidden = ('proprietor_phone', 'proprietor_name', 'paid_blocks', 'access_until', 'declared_students',
                  'plan', 'trial_ends_at')
        for role in ('student', 'teacher', 'bursary'):
            body = self.get(role, '/api/schools/{school}/').json()
            with self.subTest(role=role):
                self.assertEqual(body['name'], 'Matrix')
                self.assertIn('current_term', body)
                self.assertEqual([k for k in hidden if k in body], [])
        listed = self.get('student', '/api/schools/').json()
        listed = listed if isinstance(listed, list) else listed['results']
        self.assertNotIn('proprietor_phone', listed[0])
        self.assertIn('proprietor_phone', self.get('school_admin', '/api/schools/{school}/').json())
