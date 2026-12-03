"""A school that keeps 'automatic' on follows the date, moved by whole terms when its own calendar differs."""
from datetime import date

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.schools.models import School
from apps.schools.session import apply_auto_session, offset_for, session_for


class SessionMathTest(TestCase):

    def test_the_offset_moves_whole_terms_across_a_year_end(self):
        day = date(2027, 1, 12)                                        # 2nd Term 2026/2027
        self.assertEqual(session_for(day), ('2026/2027', '2nd Term'))
        self.assertEqual(session_for(day, -1), ('2026/2027', '1st Term'))
        self.assertEqual(session_for(day, -2), ('2025/2026', '3rd Term'))
        self.assertEqual(session_for(day, 2), ('2027/2028', '1st Term'))

    def test_a_typed_session_becomes_an_offset_that_gives_it_back(self):
        day = date(2026, 12, 3)
        for typed in (('2026/2027', '1st Term'), ('2026/2027', '2nd Term'), ('2025/2026', '3rd Term')):
            self.assertEqual(session_for(day, offset_for(*typed, today=day)), typed)


class AutoSchoolTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Auto', subdomain='auto-school', session_auto=True,
                                            current_academic_year='2026/2027', current_term='1st Term')

    def test_it_moves_to_the_new_term_and_says_when(self):
        self.assertTrue(apply_auto_session(self.school, date(2027, 1, 12)))
        self.school.refresh_from_db()
        self.assertEqual((self.school.current_academic_year, self.school.current_term), ('2026/2027', '2nd Term'))
        self.assertEqual(self.school.session_changed_on, date(2027, 1, 12))
        self.assertFalse(apply_auto_session(self.school, date(2027, 1, 13)))     # nothing new: no write

    def test_an_offset_is_kept_for_next_year_too(self):
        self.school.session_offset = -1
        self.assertTrue(apply_auto_session(self.school, date(2027, 9, 10)))
        self.assertEqual((self.school.current_academic_year, self.school.current_term), ('2026/2027', '3rd Term'))

    def test_a_school_that_set_its_own_is_left_alone(self):
        self.school.session_auto = False
        self.assertFalse(apply_auto_session(self.school, date(2027, 1, 12)))
        self.assertEqual(self.school.current_term, '1st Term')


class AutoSchoolRequestTest(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Auto', subdomain='auto-req', session_auto=True,
                                            current_academic_year='2020/2021', current_term='1st Term')
        self.admin = User.objects.create_user(username='adm', email='adm@auto.test', password='Zq7!trailing-Pass',
                                              role='school_admin', school=self.school)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_the_admin_can_press_minus_and_the_term_follows(self):
        before = session_for()
        res = self.client.patch(f'/api/schools/{self.school.pk}/', {'session_offset': -1}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.school.refresh_from_db()
        self.assertEqual(session_for(offset=-1), (self.school.current_academic_year, self.school.current_term))
        self.assertNotEqual(before, (self.school.current_academic_year, self.school.current_term))

    def test_a_typed_term_does_not_beat_automatic(self):
        self.client.patch(f'/api/schools/{self.school.pk}/', {'current_term': '3rd Term', 'current_academic_year': '2020/2021'}, format='json')
        self.school.refresh_from_db()
        self.assertEqual(session_for(), (self.school.current_academic_year, self.school.current_term))

    def test_switching_automatic_off_lets_a_typed_term_stand(self):
        res = self.client.patch(f'/api/schools/{self.school.pk}/',
                                {'session_auto': False, 'current_term': '3rd Term', 'current_academic_year': '2020/2021'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.school.refresh_from_db()
        self.assertEqual((self.school.current_academic_year, self.school.current_term), ('2020/2021', '3rd Term'))

    def test_the_offset_is_limited(self):
        res = self.client.patch(f'/api/schools/{self.school.pk}/', {'session_offset': 40}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_any_request_of_the_day_brings_the_school_up_to_date(self):
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 200)
        from rest_framework.test import APIRequestFactory
        from apps.accounts.authentication import _follow_the_date
        _follow_the_date(self.admin)
        self.school.refresh_from_db()
        self.assertEqual(session_for(), (self.school.current_academic_year, self.school.current_term))
