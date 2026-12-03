"""The migration that switches every existing school to automatic."""
import importlib
from datetime import date

from django.apps import apps
from django.test import TestCase

from apps.schools.models import School
from apps.schools.session import session_for

switch_on = importlib.import_module('apps.schools.migrations.0008_existing_schools_automatic').switch_on


class ExistingSchoolsAutomaticTest(TestCase):

    def make(self, sub, session, term):
        return School.objects.create(name=sub, subdomain=sub, current_academic_year=session, current_term=term, session_auto=False)

    def test_one_close_to_the_date_keeps_its_term_and_one_far_behind_is_moved(self):
        now_session, now_term = session_for()
        close = self.make('close-school', now_session, now_term)
        behind = self.make('behind-school', '2020/2021', '1st Term')
        broken = self.make('broken-school', 'abc', '1st Term')
        switch_on(apps, None)
        for s in (close, behind, broken):
            s.refresh_from_db()
            self.assertTrue(s.session_auto)
        self.assertEqual((close.current_academic_year, close.current_term, close.session_offset), (now_session, now_term, 0))
        self.assertIsNone(close.session_changed_on)
        for moved in (behind, broken):
            self.assertEqual((moved.current_academic_year, moved.current_term), (now_session, now_term))
            self.assertEqual(moved.session_changed_on, date.today())

    def test_a_school_one_term_off_keeps_that_as_its_shift(self):
        session, term = session_for(offset=-1)
        school = self.make('one-off', session, term)
        switch_on(apps, None)
        school.refresh_from_db()
        self.assertEqual((school.current_academic_year, school.current_term, school.session_offset), (session, term, -1))
