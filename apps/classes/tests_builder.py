"""The class builder (plan S6, tickets 9 and 19): choose arms for each level, see what will be made, then make it."""
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.levels import class_name
from apps.classes.models import Class, Level
from apps.classes.views import ClassViewSet
from apps.schools.models import School


def user(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='Some-pass-12345', role=role, school=school)


class ClassNameTest(SimpleTestCase):

    def test_short_arms_join_the_level_and_word_arms_get_a_space(self):
        self.assertEqual(class_name('JSS1', 'a'), 'JSS1A')
        self.assertEqual(class_name('JSS1', 'Gold'), 'JSS1 Gold')
        self.assertEqual(class_name('Primary 3', 'B'), 'Primary 3B')
        self.assertEqual(class_name('SS1', 'science a'), 'SS1 Science A')
        self.assertEqual(class_name('JSS1', ''), 'JSS1')

    def test_arms_can_be_given_as_a_span_a_count_or_names(self):
        arms = ClassViewSet._arms_from
        self.assertEqual(arms('A-C'), ['A', 'B', 'C'])
        self.assertEqual(arms('3'), ['A', 'B', 'C'])
        self.assertEqual(arms('Gold, Blue'), ['Gold', 'Blue'])
        self.assertEqual(arms(['a', 'b']), ['A', 'B'])
        self.assertEqual(arms('gold blue'), ['Gold', 'Blue'])
        self.assertEqual(arms(None), [''])


class BuilderTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='build-a', school_type='Mixed (Primary & Secondary)',
                                            current_academic_year='2026/2027')
        self.other = School.objects.create(name='B', subdomain='build-b')
        self.admin = user('admin@a.test', 'school_admin', self.school)
        self.teacher = user('t@a.test', 'teacher', self.school)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def build(self, levels, preview=False, user_=None, **extra):
        if user_:
            self.api.force_authenticate(user_)
        return self.api.post('/api/classes/build/', {'levels': levels, 'preview': preview, **extra}, format='json')

    def test_the_preview_says_what_will_be_made_and_makes_nothing(self):
        res = self.build([{'level': 'JSS1', 'arms': 'A-C'}, {'level': 'Primary 1', 'arms': 'Gold, Blue'}], preview=True)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data['count'], 5)
        self.assertEqual([c['name'] for c in data['will_create']], ['JSS1A', 'JSS1B', 'JSS1C', 'Primary 1 Gold', 'Primary 1 Blue'])
        self.assertFalse(data['created'])
        self.assertFalse(Class.objects.filter(school=self.school).exists())

    def test_it_makes_them_with_the_schools_year_and_the_right_level(self):
        res = self.build([{'level': 'jss1', 'arms': 'A-B'}])
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(res.json()['created'])
        rows = Class.objects.filter(school=self.school).order_by('name')
        self.assertEqual([(c.name, c.year_group, c.arm, c.academic_year) for c in rows],
                         [('JSS1A', 'JSS1', 'A', '2026/2027'), ('JSS1B', 'JSS1', 'B', '2026/2027')])

    def test_classes_that_already_exist_are_kept_and_not_made_twice(self):
        Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A')
        res = self.build([{'level': 'JSS1', 'arms': 'A-C'}])
        data = res.json()
        self.assertEqual(data['already_exist'], ['JSS1A'])
        self.assertEqual(data['count'], 2)
        self.assertEqual(Class.objects.filter(school=self.school, year_group='JSS1').count(), 3)

    def test_running_it_twice_changes_nothing_the_second_time(self):
        self.build([{'level': 'JSS1', 'arms': '2'}])
        again = self.build([{'level': 'JSS1', 'arms': '2'}])
        self.assertEqual(again.json()['count'], 0)
        self.assertEqual(Class.objects.filter(school=self.school).count(), 2)

    def test_a_level_that_is_not_the_schools_is_refused_and_nothing_is_made(self):
        res = self.build([{'level': 'JSS1', 'arms': 'A'}, {'level': 'Year 99', 'arms': 'A'}])
        self.assertEqual(res.status_code, 400)
        self.assertIn('Year 99', res.json()['error'])
        self.assertFalse(Class.objects.filter(school=self.school).exists())

    def test_a_switched_off_level_is_refused(self):
        Level.objects.filter(school=self.school, name='SS3').update(is_active=False)
        res = self.build([{'level': 'SS3', 'arms': 'A'}])
        self.assertEqual(res.status_code, 400)
        self.assertIn('switched off', res.json()['error'])

    def test_a_level_with_no_arms_is_skipped_and_nothing_at_all_is_an_error(self):
        res = self.build([{'level': 'JSS1', 'arms': 'A'}, {'level': 'JSS2', 'arms': ''}])
        self.assertEqual(res.json()['count'], 1)
        self.assertEqual(self.build([]).status_code, 400)

    def test_a_level_can_have_one_class_with_no_arm(self):
        levels = [{'level': 'Creche', 'arms': '', 'single': True}, {'level': 'Primary 1', 'arms': '', 'single': True},
                  {'level': 'JSS1', 'arms': 'A-B'}]
        res = self.build(levels)
        self.assertEqual(res.status_code, 201, res.content)
        rows = Class.objects.filter(school=self.school).order_by('name')
        self.assertEqual([(c.name, c.year_group, c.arm) for c in rows],
                         [('Creche', 'Creche', None), ('JSS1A', 'JSS1', 'A'), ('JSS1B', 'JSS1', 'B'), ('Primary 1', 'Primary 1', None)])
        self.assertEqual(self.build(levels).json()['count'], 0)                  # again: nothing new

    def test_only_no_arm_levels_is_a_valid_request(self):
        res = self.build([{'level': 'Creche', 'arms': '', 'single': True}], preview=True)
        self.assertEqual((res.status_code, res.json()['count']), (200, 1))

    def test_one_level_can_be_made_with_no_arms_at_all(self):
        res = self.api.post('/api/classes/create_level/', {'year_group': 'Nursery 1', 'arms': []}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual([(c.name, c.arm) for c in Class.objects.filter(school=self.school)], [('Nursery 1', None)])

    def test_the_same_level_twice_is_refused(self):
        self.assertEqual(self.build([{'level': 'JSS1', 'arms': 'A'}, {'level': 'JSS1', 'arms': 'B'}]).status_code, 400)

    def test_too_many_classes_at_once_is_refused(self):
        res = self.build([{'level': l, 'arms': 'A-L'} for l in ('JSS1', 'JSS2', 'JSS3', 'SS1', 'SS2', 'SS3', 'Primary 1')])
        self.assertEqual(res.status_code, 400)

    def test_a_teacher_cannot_build_classes(self):
        res = self.build([{'level': 'JSS1', 'arms': 'A'}], user_=self.teacher)
        self.assertEqual(res.status_code, 403)
        self.assertFalse(Class.objects.filter(school=self.school).exists())

    def test_the_old_one_level_action_keeps_word_arms_whole(self):
        res = self.api.post('/api/classes/create_level/', {'year_group': 'JSS1', 'arms': 'Gold, Blue'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(sorted(c.name for c in Class.objects.filter(school=self.school)), ['JSS1 Blue', 'JSS1 Gold'])

    def test_what_the_builder_makes_is_what_the_import_would_have_matched(self):
        from apps.imports import values
        self.build([{'level': 'SS1', 'arms': 'Science, Arts'}])
        resolver = values.ClassResolver(Class.objects.filter(school=self.school), Level.objects.filter(school=self.school))
        self.assertEqual(resolver.resolve('SS 1 Science').state, 'found')
        self.assertEqual(resolver.resolve('SS1-Arts').state, 'found')
