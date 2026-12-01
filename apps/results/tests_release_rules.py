"""P0-06 and P0-07: families see only what has been released (owner rule R5)."""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.comms.models import Notification
from apps.exams.models import Exam, ExamSession, ReportCard, Subject
from apps.fees.models import FeeInvoice
from apps.grades.models import Grade
from apps.guardian.models import GuardianStudent
from apps.schools.models import School
from apps.students.models import StudentProfile

PW = 'x-Strong-pass-1'
TERM, YEAR = '1st Term', '2025/2026'


def user(name, role, school):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password=PW, role=role, school=school)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Release', subdomain='release-a')
        self.admin = user('admin', 'school_admin', self.school)
        self.principal = user('principal', 'principal', self.school)
        self.teacher = user('teacher', 'teacher', self.school)
        self.bursar = user('bursar', 'bursary', self.school)
        self.cls = Class.objects.create(school=self.school, name='R1', year_group='JSS1', form_teacher=self.teacher)
        self.student = self.make_student('pupil', 'RL-1')
        self.parent = user('parent', 'parent', self.school)
        GuardianStudent.objects.create(guardian=self.parent, student=self.student)
        self.maths = Subject.objects.create(school=self.school, name='Probe M', year_group='JSS1', teacher=self.teacher)
        self.english = Subject.objects.create(school=self.school, name='Probe E', year_group='JSS1', teacher=self.teacher)

    def make_student(self, name, number):
        student = user(name, 'student', self.school)
        StudentProfile.objects.create(user=student, school=self.school, admission_no=number, class_group=self.cls)
        return student

    def mark(self, subject, status, student=None, ca1=5):
        return Grade.objects.create(school=self.school, student=student or self.student, subject=subject,
                                    term=TERM, academic_year=YEAR, ca1=ca1, results_status=status)

    def card(self, released, average='42.50', student=None, term=TERM):
        return ReportCard.objects.create(
            school=self.school, student=student or self.student, term=term, academic_year=YEAR, grades=[],
            average=Decimal(average), is_released=released,
            released_at=timezone.now() if released else None)

    def api(self, who):
        client = APIClient()
        client.force_authenticate(who)
        return client

    def rows(self, who, path):
        res = self.api(who).get(path)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        return body if isinstance(body, list) else body['results']

    def parent_view(self):
        cache.clear()
        client = APIClient()
        login = client.post('/api/auth/login/', {'email': self.parent.email, 'password': PW}, format='json')
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {login.json()["access"]}')
        res = client.get('/api/portal/children/')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()[0]


class FamiliesSeeOnlyReleasedTest(Base):
    def test_a_parent_never_sees_an_unreleased_card(self):
        self.card(released=False)
        self.assertIsNone(self.parent_view()['latest_report_card'])

    def test_a_parent_sees_the_latest_released_card_not_a_newer_hidden_one(self):
        self.card(released=True, average='61.00', term='1st Term')
        self.card(released=False, average='12.00', term='2nd Term')
        shown = self.parent_view()['latest_report_card']
        self.assertEqual((shown['term'], shown['average']), ('1st Term', 61.0))

    def test_a_student_sees_only_approved_marks(self):
        self.mark(self.maths, 'draft')
        self.assertEqual(self.rows(self.student, '/api/grades/'), [])
        Grade.objects.update(results_status='submitted')
        self.assertEqual(self.rows(self.student, '/api/grades/'), [])
        Grade.objects.update(results_status='approved')
        self.assertEqual(len(self.rows(self.student, '/api/grades/')), 1)

    def held_exam(self, released=False):
        exam = Exam.objects.create(school=self.school, title='Held paper', subject=self.maths, duration_mins=30,
                                   status='published', release_mode='on_release', results_released=released)
        ExamSession.objects.create(school=self.school, exam=exam, student=self.student, status='submitted',
                                   score=7, total_marks=10, submitted_at=timezone.now(), started_at=timezone.now())
        return exam

    def timeline(self, who):
        res = self.api(who).get(f'/api/students/{self.student.id}/timeline/')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_a_held_exam_score_stays_hidden_in_the_timeline_and_alerts(self):
        exam = self.held_exam()
        self.mark(self.maths, 'draft')
        text = str(self.timeline(self.student))
        self.assertIn('Held paper', text)
        self.assertNotIn('7/10', text)
        self.assertNotIn('Total: 5', text)
        alerts = ' '.join(Notification.objects.filter(recipient=self.student).values_list('message', flat=True))
        self.assertNotIn('7/10', alerts)
        exam.results_released = True
        exam.save(update_fields=['results_released'])
        Grade.objects.update(results_status='approved')
        text = str(self.timeline(self.student))
        self.assertIn('7/10', text)
        self.assertIn('Total: 5', text)

    def test_the_timeline_shows_each_role_only_its_part(self):
        self.mark(self.maths, 'approved')
        self.held_exam(released=True)
        FeeInvoice.objects.create(school=self.school, student=self.student, amount_due=Decimal('900'))
        kinds = lambda who: {e['type'] for e in self.timeline(who)}
        self.assertEqual(kinds(self.admin), {'grade', 'exam', 'fee'})
        self.assertEqual(kinds(self.teacher), {'grade', 'exam'})
        self.assertEqual(kinds(self.bursar), {'fee'})

    def test_the_old_code_lookup_is_gone(self):
        from django.urls import Resolver404, resolve
        with self.assertRaises(Resolver404):
            resolve('/api/portal/lookup/')


class SafeReportCardsTest(Base):
    def generate(self, who=None):
        res = self.api(who or self.admin).post('/api/results/report-cards/generate/', {
            'class_id': str(self.cls.id), 'term': TERM, 'academic_year': YEAR}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_only_approved_marks_are_used(self):
        self.mark(self.maths, 'approved', ca1=8)
        self.mark(self.english, 'draft', ca1=3)
        self.generate()
        card = ReportCard.objects.get()
        self.assertEqual([g['subject'] for g in card.grades], ['Probe M'])
        self.assertEqual(card.total_score, 8)

    def test_a_student_with_nothing_approved_is_skipped_with_the_reason(self):
        self.mark(self.maths, 'submitted')
        data = self.generate()
        self.assertEqual((data['generated'], len(data['skipped'])), (0, 1))
        self.assertIn('approved', data['skipped_details'][0]['reason'])
        self.assertFalse(ReportCard.objects.exists())

    def test_a_released_card_does_not_change(self):
        row = self.mark(self.maths, 'approved', ca1=8)
        self.generate()
        ReportCard.objects.update(is_released=True, class_rank=1)
        Grade.objects.filter(pk=row.pk).update(ca1=1, total=1)
        data = self.generate()
        card = ReportCard.objects.get()
        self.assertEqual((card.total_score, card.average, card.class_rank), (8, 8, 1))
        self.assertIn('released', data['skipped_details'][0]['reason'])

    def test_unrelease_then_generate_updates_it(self):
        row = self.mark(self.maths, 'approved', ca1=8)
        self.generate()
        card = ReportCard.objects.get()
        self.api(self.principal).post(f'/api/results/report-cards/{card.id}/release/')
        self.api(self.principal).post(f'/api/results/report-cards/{card.id}/unrelease/')
        Grade.objects.filter(pk=row.pk).update(ca1=1, total=1)
        self.generate()
        card.refresh_from_db()
        self.assertEqual((card.total_score, card.is_released), (1, False))

    def test_places_count_released_cards_without_changing_them(self):
        top = self.make_student('top', 'RL-2')
        self.card(released=True, average='90.00', student=top)
        ReportCard.objects.filter(student=top).update(class_rank=1)
        self.mark(self.maths, 'approved', ca1=8)
        self.generate()
        self.assertEqual(ReportCard.objects.get(student=self.student).class_rank, 2)
        self.assertEqual(ReportCard.objects.get(student=top).class_rank, 1)

    def test_equal_averages_share_a_place(self):
        twin = self.make_student('twin', 'RL-3')
        low = self.make_student('low', 'RL-4')
        self.mark(self.maths, 'approved', ca1=8)
        self.mark(self.maths, 'approved', ca1=8, student=twin)
        self.mark(self.maths, 'approved', ca1=2, student=low)
        self.generate()
        places = {c.student.username: c.class_rank for c in ReportCard.objects.all()}
        self.assertEqual(places, {'pupil': 1, 'twin': 1, 'low': 3})

    def test_another_schools_class_is_refused(self):
        other = School.objects.create(name='Other', subdomain='release-b')
        theirs = Class.objects.create(school=other, name='R1', year_group='JSS1')
        for class_id in (str(theirs.id), 'nonsense'):
            res = self.api(self.admin).post('/api/results/report-cards/generate/', {
                'class_id': class_id, 'term': TERM, 'academic_year': YEAR}, format='json')
            self.assertEqual(res.status_code, 400, res.content)


class ReleaseAWholeClassTest(Base):
    def release(self, who, **extra):
        return self.api(who).post('/api/results/report-cards/release_class/', {
            'class_id': str(self.cls.id), 'term': TERM, 'academic_year': YEAR, **extra}, format='json')

    def test_it_releases_only_that_class_and_term(self):
        mine = self.card(released=False)
        other_term = self.card(released=False, term='2nd Term')
        res = self.release(self.principal)
        self.assertEqual((res.status_code, res.json()['released']), (200, 1), res.content)
        mine.refresh_from_db()
        other_term.refresh_from_db()
        self.assertEqual((mine.is_released, mine.released_by_id, other_term.is_released),
                         (True, self.principal.id, False))

    def test_families_and_teachers_cannot(self):
        self.card(released=False)
        for who in (self.teacher, self.student, self.bursar):
            with self.subTest(role=who.role):
                self.assertEqual(self.release(who).status_code, 403)
        self.assertFalse(ReportCard.objects.filter(is_released=True).exists())

    def test_another_schools_class_releases_nothing(self):
        other = School.objects.create(name='Other', subdomain='release-c')
        stranger = user('stranger', 'principal', other)
        self.card(released=False)
        self.assertEqual(self.release(stranger).json()['released'], 0)
        self.assertEqual(self.release(self.principal, class_id='nonsense').status_code, 400)
