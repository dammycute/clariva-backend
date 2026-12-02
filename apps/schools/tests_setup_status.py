"""The setup checklist is worked out from the school's real data (plan 4.1, S6): a tick cannot be wrong."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.classes.models import Class, TeachingAssignment
from apps.exams.models import Subject
from apps.fees.models import FeeItem
from apps.schools.models import GradingConfig, School, SectionGrading
from apps.students.models import StudentProfile


def user(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='Some-pass-12345', role=role, school=school)


class SetupStatusTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='A', subdomain='setup-a', school_type='Secondary (JSS & SSS)')
        self.other = School.objects.create(name='B', subdomain='setup-b')
        self.admin = user('admin@a.test', 'school_admin', self.school)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.url = f'/api/schools/{self.school.id}/setup_status/'

    def steps(self):
        res = self.api.get(self.url)
        self.assertEqual(res.status_code, 200, res.content)
        return {s['id']: s for s in res.json()['steps']}

    def test_a_new_school_has_levels_and_subjects_but_nothing_else(self):
        s = self.steps()
        self.assertEqual([i for i, v in s.items() if v['done']], [2, 4])
        self.assertEqual(len(s), 10)
        self.assertIn('JSS1', s[2]['detail'])

    def test_each_step_ticks_from_real_data(self):
        cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.assertTrue(self.steps()[3]['done'])
        self.assertEqual(self.steps()[3]['detail'], '1 class')

        user('t@a.test', 'teacher', self.school)
        self.assertTrue(self.steps()[6]['done'])
        self.assertEqual(self.steps()[6]['detail'], '1 staff member')

        pupil = user('s@a.test', 'student', self.school)
        StudentProfile.objects.create(user=pupil, school=self.school, admission_no='A1', class_group=cls)
        self.assertTrue(self.steps()[8]['done'])

        FeeItem.objects.create(school=self.school, name='Tuition', amount=1000)
        self.assertTrue(self.steps()[10]['done'])

        GradingConfig.objects.create(school=self.school, components=[], grade_boundaries=[])
        self.assertTrue(self.steps()[5]['done'])

    def test_grading_also_ticks_when_a_section_scale_was_saved(self):
        SectionGrading.objects.create(school=self.school, section='primary', components=[], grade_boundaries=[])
        self.assertTrue(self.steps()[5]['done'])

    def test_who_teaches_what_counts_subjects_with_a_teacher(self):
        teacher = user('t@a.test', 'teacher', self.school)
        total = Subject.objects.filter(school=self.school, year_group__in=['JSS1', 'JSS2', 'JSS3', 'SS1', 'SS2', 'SS3']).count()
        self.assertFalse(self.steps()[7]['done'])
        Subject.objects.filter(school=self.school, name='English', year_group='JSS1').update(teacher=teacher)
        step = self.steps()[7]
        self.assertTrue(step['done'])
        self.assertEqual(step['detail'], f'1 of {total} subjects has a teacher')

    def test_a_teaching_assignment_counts_as_a_teacher_too(self):
        teacher = user('t@a.test', 'teacher', self.school)
        cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        subject = Subject.objects.filter(school=self.school, name='English', year_group='JSS1').first()
        TeachingAssignment.objects.create(school=self.school, teacher=teacher, subject=subject, class_group=cls)
        self.assertTrue(self.steps()[7]['done'])

    def test_the_school_admin_alone_is_not_staff(self):
        self.assertFalse(self.steps()[6]['done'])

    def test_staff_of_another_school_do_not_count(self):
        user('t@b.test', 'teacher', self.other)
        Class.objects.create(school=self.other, name='JSS1A', year_group='JSS1')
        s = self.steps()
        self.assertFalse(s[6]['done'])
        self.assertFalse(s[3]['done'])

    def test_a_step_that_cannot_be_worked_out_is_ticked_by_hand_and_stays_ticked(self):
        res = self.api.post(f'/api/schools/{self.school.id}/setup_mark/', {'step': 'handout'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(self.steps()[9]['done'])
        self.school.refresh_from_db()
        self.assertTrue(self.school.setup_marks['handout'])

    def test_only_known_steps_can_be_marked(self):
        for bad in ('classes', 'nonsense', '', None):
            res = self.api.post(f'/api/schools/{self.school.id}/setup_mark/', {'step': bad}, format='json')
            self.assertEqual(res.status_code, 400, bad)
        self.assertEqual(self.school.setup_marks, {})

    def test_saving_the_term_and_year_ticks_step_one(self):
        self.assertFalse(self.steps()[1]['done'])
        res = self.api.patch(f'/api/schools/{self.school.id}/', {'current_term': '2nd Term'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(self.steps()[1]['done'])
        self.assertIn('2nd Term', self.steps()[1]['detail'])

    def test_saving_other_settings_does_not_tick_it(self):
        self.api.patch(f'/api/schools/{self.school.id}/', {'name': 'New name'}, format='json')
        self.assertFalse(self.steps()[1]['done'])

    def test_teachers_and_other_schools_cannot_read_or_mark(self):
        teacher = user('t@a.test', 'teacher', self.school)
        stranger = user('admin@b.test', 'school_admin', self.other)
        for who in (teacher,):
            self.api.force_authenticate(who)
            self.assertEqual(self.api.get(self.url).status_code, 403)
            self.assertEqual(self.api.post(f'/api/schools/{self.school.id}/setup_mark/', {'step': 'handout'}, format='json').status_code, 403)
        self.api.force_authenticate(stranger)
        self.assertEqual(self.api.get(self.url).status_code, 404)
        self.assertEqual(self.api.post(f'/api/schools/{self.school.id}/setup_mark/', {'step': 'handout'}, format='json').status_code, 404)
        self.school.refresh_from_db()
        self.assertEqual(self.school.setup_marks, {})

    def test_it_sends_counts_only_never_personal_details(self):
        pupil = user('pupil@a.test', 'student', self.school)
        pupil.first_name = 'Secretname'
        pupil.save()
        StudentProfile.objects.create(user=pupil, school=self.school, admission_no='PRIVATE-9')
        body = self.api.get(self.url).content.decode()
        self.assertNotIn('Secretname', body)
        self.assertNotIn('PRIVATE-9', body)


@override_settings(BILLING_ENFORCE=True)
class BeforePaymentTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='A', subdomain='setup-unpaid', status='pending')
        self.other = School.objects.create(name='B', subdomain='setup-unpaid-b', status='pending')
        self.admin = user('admin@u.test', 'school_admin', self.school)
        self.api = APIClient()
        self.api.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(self.admin).access_token}')

    def tearDown(self):
        cache.clear()

    def test_an_unpaid_school_can_read_its_own_checklist(self):
        self.assertEqual(self.api.get(f'/api/schools/{self.school.pk}/setup_status/').status_code, 200)

    def test_another_schools_checklist_and_marking_stay_locked(self):
        self.assertEqual(self.api.get(f'/api/schools/{self.other.pk}/setup_status/').status_code, 402)
        self.assertEqual(self.api.post(f'/api/schools/{self.school.pk}/setup_mark/', {'step': 'handout'}, format='json').status_code, 402)
