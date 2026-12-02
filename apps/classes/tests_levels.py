"""Levels saved for each school (plan S3, decision D1): templates, switching on and off,
renaming, and the year and term format."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.levels import create_default_levels
from apps.classes.models import Class, Level
from apps.schools.models import School


def make(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='Some-pass-12345',
                                    role=role, school=school)


def names(school, **filters):
    return list(Level.objects.filter(school=school, **filters).order_by('order')
                .values_list('name', flat=True))


class LevelTemplateTest(TestCase):

    def test_a_secondary_school_starts_with_jss_and_ss_on(self):
        school = School.objects.create(name='S', subdomain='lv-sec', school_type='Secondary (JSS & SSS)')
        self.assertEqual(names(school, is_active=True),
                         ['JSS1', 'JSS2', 'JSS3', 'SS1', 'SS2', 'SS3'])

    def test_every_template_level_exists_but_unused_sections_are_off(self):
        school = School.objects.create(name='S', subdomain='lv-all', school_type='Secondary (JSS & SSS)')
        self.assertEqual(Level.objects.filter(school=school).count(), 16)
        self.assertEqual(names(school, section='primary', is_active=True), [])
        self.assertIn('Nursery 1', names(school, section='early_years'))
        self.assertIn('Primary 6', names(school, section='primary'))

    def test_school_types_pick_the_sections(self):
        for kind, expected in [
            ('Primary', {'primary'}),
            ('Nursery', {'early_years'}),
            ('Mixed (Primary & Secondary)',
             {'early_years', 'primary', 'junior_secondary', 'senior_secondary'}),
            ('', {'junior_secondary', 'senior_secondary'}),
        ]:
            school = School.objects.create(name=kind or 'blank', subdomain=f'lv-{len(kind)}{kind[:3].lower()}',
                                           school_type=kind)
            on = set(Level.objects.filter(school=school, is_active=True).values_list('section', flat=True))
            self.assertEqual(on, expected, kind)

    def test_levels_lead_to_the_next_one(self):
        school = School.objects.create(name='S', subdomain='lv-next')
        by_name = {l.name: l for l in Level.objects.filter(school=school)}
        self.assertEqual(by_name['JSS3'].next_level.name, 'SS1')
        self.assertEqual(by_name['Primary 6'].next_level.name, 'JSS1')
        self.assertEqual(by_name['Kindergarten'].next_level.name, 'Primary 1')
        self.assertIsNone(by_name['SS3'].next_level)

    def test_running_the_template_twice_changes_nothing(self):
        school = School.objects.create(name='S', subdomain='lv-twice')
        before = Level.objects.filter(school=school).count()
        create_default_levels(school)
        self.assertEqual(Level.objects.filter(school=school).count(), before)

    def test_a_year_group_already_in_use_is_kept_as_a_level(self):
        school = School.objects.create(name='S', subdomain='lv-old')
        Level.objects.filter(school=school).delete()
        Class.objects.create(school=school, name='Year 7A', year_group='Year 7')
        create_default_levels(school, keep_in_use=True)
        self.assertIn('Year 7', names(school, is_active=True))


class LevelApiTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='lva', school_type='Secondary (JSS & SSS)')
        self.other = School.objects.create(name='B', subdomain='lvb')
        self.admin = make('admin@a.test', 'school_admin', self.school)
        self.teacher = make('teacher@a.test', 'teacher', self.school)
        self.other_admin = make('admin@b.test', 'school_admin', self.other)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def level(self, name, school=None):
        return Level.objects.get(school=school or self.school, name=name)

    def rows(self, res):
        data = res.json()
        return data['results'] if isinstance(data, dict) else data

    def test_everyone_in_the_school_reads_only_its_own_levels(self):
        self.client.force_authenticate(self.teacher)
        res = self.client.get('/api/classes/levels/?page_size=100')
        self.assertEqual(res.status_code, 200)
        got = self.rows(res)
        self.assertEqual(len(got), 16)
        ids = {str(l.id) for l in Level.objects.filter(school=self.other)}
        self.assertFalse(ids & {r['id'] for r in got})

    def test_a_teacher_cannot_change_levels(self):
        self.client.force_authenticate(self.teacher)
        res = self.client.patch(f'/api/classes/levels/{self.level("JSS1").id}/', {'is_active': False}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertTrue(self.level('JSS1').is_active)

    def test_another_schools_admin_cannot_reach_a_level(self):
        self.client.force_authenticate(self.other_admin)
        res = self.client.patch(f'/api/classes/levels/{self.level("JSS1").id}/', {'is_active': False}, format='json')
        self.assertEqual(res.status_code, 404)

    def test_admin_switches_a_level_off(self):
        res = self.client.patch(f'/api/classes/levels/{self.level("SS3").id}/', {'is_active': False}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(self.level('SS3').is_active)

    def test_admin_switches_a_whole_section_on(self):
        res = self.client.post('/api/classes/levels/set_section/',
                               {'section': 'primary', 'active': True}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(names(self.school, section='primary', is_active=True),
                         [f'Primary {i}' for i in range(1, 7)])

    def test_a_section_name_must_be_a_real_one(self):
        res = self.client.post('/api/classes/levels/set_section/',
                               {'section': 'university', 'active': True}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_a_level_not_in_use_can_be_renamed(self):
        res = self.client.patch(f'/api/classes/levels/{self.level("SS3").id}/', {'name': 'Year 12'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Level.objects.get(pk=self.level('Year 12').pk).name, 'Year 12')

    def test_renaming_a_level_renames_its_subjects_too(self):
        from apps.exams.models import Subject
        self.assertTrue(Subject.objects.filter(school=self.school, year_group='SS3').exists())
        self.client.patch(f'/api/classes/levels/{self.level("SS3").id}/', {'name': 'Year 12'}, format='json')
        self.assertFalse(Subject.objects.filter(school=self.school, year_group='SS3').exists())
        self.assertTrue(Subject.objects.filter(school=self.school, year_group='Year 12').exists())

    def test_a_level_in_use_cannot_be_renamed(self):
        Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        res = self.client.patch(f'/api/classes/levels/{self.level("JSS1").id}/', {'name': 'Year 7'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertTrue(Level.objects.filter(school=self.school, name='JSS1').exists())

    def test_two_levels_cannot_share_a_name_even_in_other_letters(self):
        res = self.client.patch(f'/api/classes/levels/{self.level("SS3").id}/', {'name': 'jss1'}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_a_level_in_use_cannot_be_deleted_and_an_unused_one_can(self):
        Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.assertEqual(self.client.delete(f'/api/classes/levels/{self.level("JSS1").id}/').status_code, 400)
        self.assertEqual(self.client.delete(f'/api/classes/levels/{self.level("SS3").id}/').status_code, 204)

    def test_admin_adds_a_level_at_the_end(self):
        res = self.client.post('/api/classes/levels/',
                               {'name': 'Year 13', 'section': 'senior_secondary'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        last = Level.objects.filter(school=self.school).order_by('-order').first()
        self.assertEqual(last.name, 'Year 13')
        self.assertEqual(last.school_id, self.school.id)

    def test_next_level_must_belong_to_the_same_school(self):
        theirs = self.level('JSS1', self.other)
        res = self.client.patch(f'/api/classes/levels/{self.level("SS3").id}/',
                                {'next_level': str(theirs.id)}, format='json')
        self.assertEqual(res.status_code, 400)


class ClassesFollowLevelsTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='lvc', school_type='Mixed (Primary & Secondary)')
        self.admin = make('admin@c.test', 'school_admin', self.school)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def make_level(self, year_group, arms='A-B'):
        return self.client.post('/api/classes/create_level/',
                                {'year_group': year_group, 'arms': arms, 'academic_year': '2026/2027'},
                                format='json')

    def test_a_level_with_a_space_keeps_its_written_form(self):
        res = self.make_level('primary 1')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(sorted(Class.objects.filter(school=self.school).values_list('name', flat=True)),
                         ['Primary 1A', 'Primary 1B'])
        self.assertEqual(set(Class.objects.filter(school=self.school).values_list('year_group', flat=True)),
                         {'Primary 1'})

    def test_a_name_that_is_not_one_of_the_levels_is_refused(self):
        res = self.make_level('Year 9')
        self.assertEqual(res.status_code, 400)
        self.assertIn('level', res.json()['error'].lower())

    def test_a_switched_off_level_is_refused(self):
        Level.objects.filter(school=self.school, name='SS3').update(is_active=False)
        res = self.make_level('SS3')
        self.assertEqual(res.status_code, 400)
        self.assertIn('off', res.json()['error'].lower())

    def test_a_school_with_no_levels_keeps_the_old_behaviour(self):
        Level.objects.filter(school=self.school).delete()
        res = self.make_level('jss1')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(Class.objects.filter(school=self.school, name='JSS1A').exists())


class YearAndTermFormatTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='lvy')
        self.admin = make('admin@y.test', 'school_admin', self.school)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def patch(self, **body):
        return self.client.patch(f'/api/schools/{self.school.id}/', body, format='json')

    def test_a_good_year_is_saved(self):
        res = self.patch(current_academic_year='2026/2027')
        self.assertEqual(res.status_code, 200, res.content)
        self.school.refresh_from_db()
        self.assertEqual(self.school.current_academic_year, '2026/2027')

    def test_a_year_in_the_wrong_shape_is_refused(self):
        for bad in ['2026-27', '2026/27', '2026', 'this year', '2026/2028', '2027/2026']:
            res = self.patch(current_academic_year=bad)
            self.assertEqual(res.status_code, 400, bad)
        self.school.refresh_from_db()
        self.assertEqual(self.school.current_academic_year, '2025/2026')

    def test_a_term_must_be_one_of_the_three(self):
        self.assertEqual(self.patch(current_term='4th Term').status_code, 400)
        self.assertEqual(self.patch(current_term='2nd Term').status_code, 200)


from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class BackfillMigrationTest(TransactionTestCase):
    """Schools that exist before levels were saved get theirs, and nothing is renamed."""

    # The schools migration is pinned too, so the old-state School model has every column the table has.
    before = [('classes', '0002_level'), ('schools', '0005_setup_marks')]
    after = [('classes', '0003_fill_levels_for_existing_schools'), ('schools', '0005_setup_marks')]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_an_existing_school_keeps_what_it_uses_and_gets_jss_and_ss(self):
        old = self.migrate(self.before)
        School = old.get_model('schools', 'School')
        Class = old.get_model('classes', 'Class')
        school = School.objects.create(name='Old', subdomain='old-school')
        Class.objects.create(school=school, name='Year 7A', year_group='Year 7')
        Class.objects.create(school=school, name='JSS1A', year_group='JSS1')

        new = self.migrate(self.after)
        Level = new.get_model('classes', 'Level')
        got = {l.name: l for l in Level.objects.filter(school_id=school.id)}
        self.assertEqual(len(got), 17)                         # 16 in the template plus Year 7
        self.assertTrue(got['JSS1'].is_active and got['SS3'].is_active)
        self.assertFalse(got['Primary 1'].is_active)
        self.assertTrue(got['Year 7'].is_active)
        self.assertEqual(got['JSS3'].next_level.name, 'SS1')
        Class = new.get_model('classes', 'Class')
        self.assertEqual(sorted(Class.objects.filter(school_id=school.id).values_list('year_group', flat=True)),
                         ['JSS1', 'Year 7'])
