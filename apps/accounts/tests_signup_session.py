"""Signing up a school: it starts in the right session and term, and it is not slow."""
from datetime import date

from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.classes.models import Level
from apps.exams.models import Subject
from apps.schools.models import School
from apps.schools.session import guess_session_and_term


def payload(**extra):
    base = {
        'email': 'owner@signup.test', 'password': 'Zq7!trailing-Pass', 'first_name': 'Ada', 'last_name': 'Obi',
        'phone': '08000000000', 'school_name': 'Signup School', 'school_subdomain': 'signup-school',
        'school_type': 'secondary', 'school_students': 80,
    }
    base.update(extra)
    return base


class SignupSessionTest(TestCase):

    def setUp(self):
        cache.clear()

    def post(self, **extra):
        return APIClient().post('/api/auth/onboard/', payload(**extra), format='json')

    def test_the_session_and_term_typed_at_sign_up_are_kept(self):
        res = self.post(school_session='2026/2027', school_term='2nd Term')
        self.assertEqual(res.status_code, 201, res.content)
        school = School.objects.get(subdomain='signup-school')
        self.assertEqual((school.current_academic_year, school.current_term), ('2026/2027', '2nd Term'))

    def test_left_out_it_follows_todays_date_not_a_stale_default(self):
        self.assertEqual(self.post().status_code, 201)
        school = School.objects.get(subdomain='signup-school')
        self.assertEqual((school.current_academic_year, school.current_term), guess_session_and_term())

    def test_a_session_that_is_not_two_following_years_is_refused(self):
        for bad in ('2026', '2026/2028', 'abc', '2026-2027'):
            res = self.post(school_session=bad)
            self.assertEqual(res.status_code, 400, bad)
            self.assertIn('school_session', res.json())
        self.assertEqual(self.post(school_term='4th Term').status_code, 400)

    def test_the_guess_matches_the_nigerian_school_year(self):
        cases = {
            date(2026, 9, 10): ('2026/2027', '1st Term'), date(2026, 12, 3): ('2026/2027', '1st Term'),
            date(2027, 1, 12): ('2026/2027', '2nd Term'), date(2027, 4, 30): ('2026/2027', '2nd Term'),
            date(2027, 5, 5): ('2026/2027', '3rd Term'), date(2027, 7, 20): ('2026/2027', '3rd Term'),
            date(2027, 8, 15): ('2027/2028', '1st Term'),
        }
        for day, expected in cases.items():
            self.assertEqual(guess_session_and_term(day), expected, day)

    def test_a_new_school_gets_its_levels_and_starter_subjects(self):
        self.post()
        school = School.objects.get(subdomain='signup-school')
        self.assertEqual(Level.objects.filter(school=school).count(), 16)
        levels = {l.name: l for l in Level.objects.filter(school=school)}
        self.assertEqual(levels['JSS1'].next_level.name, 'JSS2')          # promotion still leads somewhere
        self.assertIsNone(levels['SS3'].next_level)
        self.assertTrue(levels['JSS1'].is_active)
        self.assertFalse(levels['Primary 1'].is_active)                    # a secondary school starts secondary
        self.assertEqual(Subject.objects.filter(school=school, year_group='JSS1').count(), 15)
        self.assertEqual(Subject.objects.filter(school=school, year_group='Primary 1').count(), 0)

    def test_signing_up_takes_a_few_queries_not_hundreds(self):
        with CaptureQueriesContext(connection) as q:
            self.assertEqual(self.post().status_code, 201)
        self.assertLess(len(q), 90, f'{len(q)} queries to sign up a school')
