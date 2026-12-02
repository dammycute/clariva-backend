"""Grading by section (plan S4, decision D3): nursery, primary and secondary can each be marked
their own way; a secondary school that changed nothing is marked exactly as before."""
from decimal import Decimal

from apps.classes.models import Class
from apps.exams.models import ReportCard, Subject
from apps.grades.models import Grade
from apps.grades.tests import GradeTestBase, make_user
from apps.schools.grading import grading_for, section_of
from apps.schools.models import GradingConfig, SectionGrading
from apps.students.models import StudentProfile


class WhichGradingAppliesTest(GradeTestBase):

    def test_a_year_group_is_matched_to_its_section(self):
        self.assertEqual(section_of(self.school.id, 'JSS1'), 'junior_secondary')
        self.assertEqual(section_of(self.school.id, 'primary 3'), 'primary')
        self.assertEqual(section_of(self.school.id, 'Nursery 2'), 'early_years')
        self.assertIsNone(section_of(self.school.id, 'Year 99'))
        self.assertIsNone(section_of(self.school.id, None))

    def test_secondary_keeps_the_school_default(self):
        scale = grading_for(self.school.id, 'SS2')
        self.assertEqual(scale.total_possible, 100)
        self.assertEqual(scale.get_grade(80), 'A1')
        self.assertEqual(grading_for(self.school.id).get_grade(80), 'A1')   # no year group: unchanged

    def test_primary_has_its_own_starting_scale(self):
        scale = grading_for(self.school.id, 'Primary 3')
        self.assertEqual(scale.get_grade(90), 'A')
        self.assertEqual(scale.get_grade(55), 'C')
        self.assertEqual(scale.get_grade(10), 'F')
        self.assertEqual(scale.total_possible, 100)

    def test_early_years_has_no_marks_yet(self):
        scale = grading_for(self.school.id, 'Nursery 1')
        self.assertEqual(scale.total_possible, 0)
        self.assertEqual(scale.get_grade(50), '—')
        self.assertTrue(all(c['enabled'] is False for c in scale.components))

    def test_a_saved_section_scale_wins(self):
        SectionGrading.objects.create(
            school=self.school, section='primary',
            components=[{'key': 'exam', 'label': 'Exam', 'max': 50, 'enabled': True}],
            grade_boundaries=[{'name': 'P', 'min_pct': 40}, {'name': 'F', 'min_pct': 0}])
        scale = grading_for(self.school.id, 'Primary 1')
        self.assertEqual(scale.total_possible, 50)
        self.assertEqual(scale.get_grade(30), 'P')
        self.assertEqual(grading_for(self.school.id, 'JSS1').get_grade(80), 'A1')   # others untouched

    def test_one_school_never_reads_anothers_scale(self):
        SectionGrading.objects.create(
            school=self.other, section='primary',
            components=[{'key': 'exam', 'label': 'Exam', 'max': 50, 'enabled': True}],
            grade_boundaries=[{'name': 'Pass', 'min_pct': 0}])
        self.assertEqual(grading_for(self.school.id, 'Primary 1').get_grade(10), 'F')


class MarksFollowTheSectionTest(GradeTestBase):

    def setUp(self):
        super().setUp()
        self.primary_class = Class.objects.create(school=self.school, name='Primary 3A', year_group='Primary 3')
        self.primary_subject = Subject.objects.create(
            school=self.school, name='Probe Number Work', year_group='Primary 3', teacher=self.teacher)
        self.pupil = make_user('pupil@a.test', 'student', self.school)
        StudentProfile.objects.create(user=self.pupil, school=self.school, admission_no='A-P1',
                                      class_group=self.primary_class)

    def primary(self, **overrides):
        return self.marks(**{'student': str(self.pupil.id), 'subject': str(self.primary_subject.id),
                             'ca1': 18, 'ca2': 18, 'assignment': None, 'exam': 54, **overrides})

    def test_a_primary_mark_gets_the_primary_letter(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.primary(), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        saved = Grade.objects.get(student=self.pupil, subject=self.primary_subject)
        self.assertEqual(float(saved.total), 90.0)
        self.assertEqual(saved.grade, 'A')

    def test_the_same_total_in_secondary_keeps_the_secondary_letter(self):
        res = self.as_user(self.teacher).post(
            '/api/grades/', self.marks(ca1=10, ca2=10, assignment=10, exam=60), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(self.saved().grade, 'A1')

    def test_primary_limits_are_the_primary_ones(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.primary(ca1=25), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('20', str(res.json()))

    def test_primary_has_no_assignment_mark_by_default(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.primary(assignment=5), format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('turned off', str(res.json()))


class SectionGradingApiTest(GradeTestBase):

    def url(self, query=''):
        return f'/api/schools/{self.school.id}/grading/{query}'

    def test_the_plain_call_still_returns_the_school_default(self):
        res = self.as_user(self.admin).get(self.url())
        self.assertEqual(res.status_code, 200)
        self.assertIn('grade_boundaries', res.json())

    def test_reading_a_section_shows_its_starting_scale(self):
        data = self.as_user(self.admin).get(self.url('?section=primary')).json()
        self.assertEqual(data['section'], 'primary')
        self.assertFalse(data['is_custom'])
        self.assertEqual(data['grade_boundaries'][0]['name'], 'A')

    def test_the_scale_for_a_year_group_can_be_asked_for_directly(self):
        data = self.as_user(self.teacher).get(self.url('?year_group=Primary 2')).json()
        self.assertEqual(data['section'], 'primary')
        data = self.as_user(self.teacher).get(self.url('?year_group=JSS1')).json()
        self.assertEqual(data['grade_boundaries'][0]['name'], 'A1')

    def test_admin_saves_a_section_and_it_is_used(self):
        body = {'components': [{'key': 'exam', 'label': 'Exam', 'max': 50, 'enabled': True}],
                'grade_boundaries': [{'name': 'P', 'min_pct': 40}, {'name': 'F', 'min_pct': 0}]}
        res = self.as_user(self.admin).put(self.url('?section=primary'), body, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['is_custom'])
        self.assertEqual(grading_for(self.school.id, 'Primary 4').get_grade(30), 'P')
        self.assertEqual(GradingConfig.objects.get(school=self.school).total_possible, 100)

    def test_a_teacher_cannot_save_a_section(self):
        res = self.as_user(self.teacher).put(self.url('?section=primary'), {'components': [], 'grade_boundaries': []},
                                             format='json')
        self.assertEqual(res.status_code, 403)

    def test_a_scale_must_make_sense(self):
        good = [{'key': 'exam', 'label': 'Exam', 'max': 100, 'enabled': True}]
        for body in [
            {'components': good, 'grade_boundaries': []},
            {'components': good, 'grade_boundaries': [{'name': 'A', 'min_pct': 50}]},         # nothing for 0%
            {'components': good, 'grade_boundaries': [{'name': '', 'min_pct': 0}]},
            {'components': good, 'grade_boundaries': [{'name': 'A', 'min_pct': 120}, {'name': 'B', 'min_pct': 0}]},
            {'components': [{'key': 'exam', 'label': 'Exam', 'max': 0, 'enabled': True}],
             'grade_boundaries': [{'name': 'A', 'min_pct': 0}]},
            {'components': [{'key': 'weird', 'label': 'X', 'max': 5, 'enabled': True}],
             'grade_boundaries': [{'name': 'A', 'min_pct': 0}]},
        ]:
            res = self.as_user(self.admin).put(self.url('?section=primary'), body, format='json')
            self.assertEqual(res.status_code, 400, body)
        self.assertFalse(SectionGrading.objects.filter(school=self.school).exists())

    def test_an_unknown_section_is_refused(self):
        res = self.as_user(self.admin).get(self.url('?section=university'))
        self.assertEqual(res.status_code, 400)

    def test_admin_goes_back_to_the_starting_scale(self):
        SectionGrading.objects.create(school=self.school, section='primary',
                                      components=[{'key': 'exam', 'label': 'Exam', 'max': 50, 'enabled': True}],
                                      grade_boundaries=[{'name': 'Pass', 'min_pct': 0}])
        res = self.as_user(self.admin).delete(self.url('?section=primary'))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(SectionGrading.objects.filter(school=self.school).exists())
        self.assertEqual(grading_for(self.school.id, 'Primary 1').get_grade(90), 'A')

    def test_another_schools_admin_cannot_save_here(self):
        outsider = make_user('admin@b.test', 'school_admin', self.other)
        res = self.as_user(outsider).put(self.url('?section=primary'), {'components': [], 'grade_boundaries': []},
                                         format='json')
        self.assertIn(res.status_code, (403, 404))
        self.assertFalse(SectionGrading.objects.filter(school=self.school).exists())


class ReportCardKeyTest(GradeTestBase):
    """The key printed on a card is the one the marks were graded with, kept on the card."""

    def setUp(self):
        super().setUp()
        self.cls3 = Class.objects.create(school=self.school, name='Primary 3A', year_group='Primary 3')
        self.subject3 = Subject.objects.create(school=self.school, name='Probe Number Work',
                                               year_group='Primary 3', teacher=self.teacher)
        self.pupil = make_user('pupil2@a.test', 'student', self.school)
        StudentProfile.objects.create(user=self.pupil, school=self.school, admission_no='A-P2',
                                      class_group=self.cls3)
        Grade.objects.create(school=self.school, student=self.pupil, subject=self.subject3,
                             term='1st Term', academic_year='2025/2026', ca1=18, ca2=18, exam=54,
                             results_status='approved')

    def generate(self, cls):
        return self.as_user(self.admin).post('/api/results/report-cards/generate/', {
            'class_id': str(cls.id), 'term': '1st Term', 'academic_year': '2025/2026'}, format='json')

    def test_a_primary_card_keeps_the_primary_key_and_total(self):
        res = self.generate(self.cls3)
        self.assertEqual(res.status_code, 200, res.content)
        card = ReportCard.objects.get(student=self.pupil)
        self.assertEqual([b['name'] for b in card.grading_key][:2], ['A', 'B'])
        self.assertEqual(card.total_possible, Decimal('100'))

    def test_the_key_does_not_change_when_settings_change_later(self):
        self.generate(self.cls3)
        SectionGrading.objects.create(school=self.school, section='primary',
                                      components=[{'key': 'exam', 'label': 'Exam', 'max': 50, 'enabled': True}],
                                      grade_boundaries=[{'name': 'Pass', 'min_pct': 0}])
        card = ReportCard.objects.get(student=self.pupil)
        self.assertEqual(card.grading_key[0]['name'], 'A')

    def test_the_card_api_sends_the_key(self):
        self.generate(self.cls3)
        res = self.as_user(self.admin).get('/api/results/report-cards/')
        rows = res.json()['results'] if isinstance(res.json(), dict) else res.json()
        self.assertEqual(rows[0]['grading_key'][0]['name'], 'A')

    def test_a_secondary_card_keeps_the_waec_key(self):
        student = make_user('jss@a.test', 'student', self.school)
        StudentProfile.objects.create(user=student, school=self.school, admission_no='A-J1', class_group=self.cls)
        Grade.objects.create(school=self.school, student=student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=8, ca2=8, assignment=8, exam=60,
                             results_status='approved')
        self.generate(self.cls)
        card = ReportCard.objects.get(student=student)
        self.assertEqual(card.grading_key[0]['name'], 'A1')
        self.assertEqual(len(card.grading_key), 9)


class StarterSubjectsFollowSectionsTest(GradeTestBase):

    def names(self, year_group):
        return set(Subject.objects.filter(school=self.school, year_group=year_group)
                   .values_list('name', flat=True))

    def test_a_new_primary_school_gets_primary_subjects_and_no_secondary_ones(self):
        from apps.schools.models import School
        school = School.objects.create(name='Pri', subdomain='pri-only', school_type='Primary')
        got = set(Subject.objects.filter(school=school).values_list('year_group', flat=True))
        self.assertEqual(got, {f'Primary {n}' for n in range(1, 7)})
        self.assertIn('Mathematics', set(Subject.objects.filter(
            school=school, year_group='Primary 4').values_list('name', flat=True)))

    def test_switching_primary_on_adds_its_starter_subjects_once(self):
        self.assertEqual(self.names('Primary 2'), set())
        admin = self.as_user(self.admin)
        for _ in range(2):
            res = admin.post('/api/classes/levels/set_section/', {'section': 'primary', 'active': True}, format='json')
            self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('English Studies', self.names('Primary 2'))
        self.assertEqual(Subject.objects.filter(school=self.school, year_group='Primary 2',
                                                name='English Studies').count(), 1)

    def test_switching_one_level_on_adds_just_that_levels_subjects(self):
        from apps.classes.models import Level
        level = Level.objects.get(school=self.school, name='Primary 5')
        res = self.as_user(self.admin).patch(f'/api/classes/levels/{level.id}/', {'is_active': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('Mathematics', self.names('Primary 5'))
        self.assertEqual(self.names('Primary 6'), set())

    def test_early_years_get_no_subjects_until_comment_reports_exist(self):
        self.as_user(self.admin).post('/api/classes/levels/set_section/',
                                      {'section': 'early_years', 'active': True}, format='json')
        self.assertEqual(self.names('Nursery 1'), set())

    def test_subjects_that_were_changed_are_left_alone(self):
        self.as_user(self.admin).post('/api/classes/levels/set_section/', {'section': 'primary', 'active': True}, format='json')
        Subject.objects.filter(school=self.school, year_group='Primary 1', name='Mathematics').update(name='Number Work')
        self.as_user(self.admin).post('/api/classes/levels/set_section/', {'section': 'primary', 'active': True}, format='json')
        self.assertIn('Number Work', self.names('Primary 1'))
