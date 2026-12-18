"""Tutorial centres (day 1): the account type, no parent logins, and the reserved names."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Level
from apps.schools.centres import TUTORIAL_CENTRE, is_centre
from apps.schools.models import School
from apps.students.models import StudentProfile
from apps.students.serializers import parent_login

PASSWORD = 'Strong-pass-123'


class CentreTypeTest(TestCase):

    def test_only_a_tutorial_type_is_a_centre(self):
        self.assertTrue(is_centre(School(school_type=TUTORIAL_CENTRE)))
        self.assertTrue(is_centre(School(school_type='tutorial_centre')))
        self.assertFalse(is_centre(School(school_type='Secondary (JSS & SSS)')))
        self.assertFalse(is_centre(School(school_type=None)))
        self.assertFalse(is_centre(None))

    def test_a_centre_starts_with_senior_secondary_levels_only(self):
        school = School.objects.create(name='Bright Minds', subdomain='bright-lv', school_type=TUTORIAL_CENTRE)
        on = set(Level.objects.filter(school=school, is_active=True).values_list('section', flat=True))
        self.assertEqual(on, {'senior_secondary'})

    def test_sign_up_as_a_centre(self):
        cache.clear()
        res = APIClient().post('/api/auth/onboard/', {
            'email': 'owner@centre.test', 'password': 'Zq7!trailing-Pass', 'first_name': 'Ada', 'last_name': 'Obi',
            'phone': '08000000000', 'school_name': 'Bright Minds', 'school_subdomain': 'bright-minds',
            'school_type': TUTORIAL_CENTRE, 'school_students': 40,
        }, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(is_centre(School.objects.get(subdomain='bright-minds')))


class CentreAccountTest(TestCase):

    def setUp(self):
        self.centre = School.objects.create(name='Bright Minds', subdomain='bright-pl', school_type=TUTORIAL_CENTRE)
        self.school = School.objects.create(name='Queens', subdomain='queens-pl', school_type='Secondary')
        self.admin = User.objects.create_user(username='c-admin', email='c@x.test', password=PASSWORD,
                                              role='school_admin', school=self.centre)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def student(self, school, number):
        user = User.objects.create_user(username=f'stu-{number}', email=f'{number}@x.test', password=PASSWORD,
                                        role='student', school=school)
        StudentProfile.objects.create(user=user, school=school, admission_no=number)
        return user

    def test_me_says_whether_it_is_a_centre(self):
        self.assertIs(self.api.get('/api/auth/me/').json()['is_centre'], True)
        other = User.objects.create_user(username='s-admin', email='s@x.test', password=PASSWORD,
                                         role='school_admin', school=self.school)
        self.api.force_authenticate(other)
        self.assertIs(self.api.get('/api/auth/me/').json()['is_centre'], False)

    def test_a_centre_student_gets_no_parent_login(self):
        self.assertEqual(parent_login(self.student(self.centre, 'C-1')), '')
        self.assertFalse(User.objects.filter(role='parent').exists())

    def test_a_school_student_still_gets_one(self):
        self.assertTrue(parent_login(self.student(self.school, 'S-1')))
        self.assertTrue(User.objects.filter(role='parent').exists())

    def test_resetting_a_parent_password_is_refused_for_a_centre(self):
        student = self.student(self.centre, 'C-2')
        res = self.api.post(f'/api/students/{student.pk}/reset_parent_password/')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Tutorial centres', res.json()['error'])
        self.assertFalse(User.objects.filter(role='parent').exists())


class ReservedNamesTest(TestCase):

    def test_tms_cannot_be_taken(self):
        cache.clear()
        for name in ('tms', 'centres', 'prep'):
            res = APIClient().post('/api/auth/onboard/', {
                'email': f'{name}@x.test', 'password': 'Zq7!trailing-Pass', 'first_name': 'A', 'last_name': 'B',
                'phone': '08000000000', 'school_name': 'X', 'school_subdomain': name, 'school_students': 10,
            }, format='json')
            self.assertEqual(res.status_code, 400, name)
            self.assertIn('school_subdomain', res.json())


class CentreAddressTest(TestCase):
    """The sign-in page asks which kind of account an address belongs to, so a centre sees centre words."""

    def lookup(self, sub):
        cache.clear()
        return APIClient().get(f'/api/schools/by-domain/?host={sub}.localhost').data

    def test_the_address_says_if_it_is_a_centre(self):
        School.objects.create(name='Bright Minds', subdomain='bright-ad', school_type=TUTORIAL_CENTRE)
        School.objects.create(name='Queens', subdomain='queens-ad', school_type='Secondary (JSS & SSS)')
        self.assertTrue(self.lookup('bright-ad')['school']['is_centre'])
        self.assertFalse(self.lookup('queens-ad')['school']['is_centre'])


class SchoolTypePriceTest(TestCase):
    """Review P1-01: the type decides the price, so a school's own admin cannot change it, and only the exact
    centre type is a centre."""

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens', subdomain='queens-p1', school_type='Secondary (JSS & SSS)')
        self.admin = User.objects.create_user(username='p1-admin', email='p1@x.test', password=PASSWORD,
                                              role='school_admin', school=self.school)

    def patch(self, user, **data):
        api = APIClient()
        api.force_authenticate(user)
        return api.patch(f'/api/schools/{self.school.pk}/', data, format='json')

    def test_a_school_admin_cannot_turn_the_school_into_a_centre(self):
        from apps.billing.services import school_billing
        res = self.patch(self.admin, school_type=TUTORIAL_CENTRE, name='Queens College')
        self.assertEqual(res.status_code, 200, res.content)
        self.school.refresh_from_db()
        self.assertEqual((self.school.school_type, self.school.name), ('Secondary (JSS & SSS)', 'Queens College'))
        self.assertFalse(is_centre(self.school))
        self.assertFalse(school_billing(self.school.pk)['centre'])

    def test_the_platform_admin_still_can(self):
        boss = User.objects.create_user(username='p1-boss', email='boss@x.test', password=PASSWORD, role='super_admin')
        self.assertEqual(self.patch(boss, school_type=TUTORIAL_CENTRE).status_code, 200)
        self.school.refresh_from_db()
        self.assertTrue(is_centre(self.school))

    def test_only_the_exact_centre_type_counts(self):
        from apps.billing.services import is_centre_type
        for text in ('Tutorial centre', ' tutorial  CENTRE ', 'tutorial_centre', 'Tutorial-Centre'):
            self.assertTrue(is_centre_type(text), text)
        for text in ('Secondary and tutorial', 'Tutorial', 'Tutorial centre and secondary', 'tutorials', '', None):
            self.assertFalse(is_centre_type(text), text)

    def test_sign_up_saves_the_exact_centre_type_and_prices_other_text_as_a_school(self):
        def sign_up(subdomain, school_type):
            res = APIClient().post('/api/auth/onboard/', {
                'email': f'owner@{subdomain}.test', 'password': 'Zq7!trailing-Pass', 'first_name': 'Ada',
                'last_name': 'Obi', 'phone': '08000000000', 'school_name': subdomain, 'school_subdomain': subdomain,
                'school_type': school_type, 'school_students': 40,
            }, format='json')
            self.assertEqual(res.status_code, 201, res.content)
            return School.objects.get(subdomain=subdomain)
        centre = sign_up('centre-p1', ' tutorial centre ')
        self.assertEqual(centre.school_type, TUTORIAL_CENTRE)
        self.assertTrue(is_centre(centre))
        mixed = sign_up('mixed-p1', 'Secondary and tutorial')
        self.assertEqual(mixed.school_type, 'Secondary and tutorial')
        self.assertFalse(is_centre(mixed))


class PaidPlanTypeChangeTest(TestCase):
    """Review P1-01 follow-up: while a paid plan runs, even the platform admin cannot move a school between
    a school and a centre, since `paid_blocks` would change meaning."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        cache.clear()
        self.today = timezone.localdate()
        self.school = School.objects.create(name='Queens', subdomain='queens-pp', school_type='Secondary',
                                            paid_blocks=2, access_until=self.today + timedelta(days=30))
        self.boss = User.objects.create_user(username='pp-boss', email='pp@x.test', password=PASSWORD,
                                             role='super_admin')

    def patch(self, **data):
        api = APIClient()
        api.force_authenticate(self.boss)
        return api.patch(f'/api/schools/{self.school.pk}/', data, format='json')

    def test_blocked_with_a_clear_message_while_paid(self):
        res = self.patch(school_type=TUTORIAL_CENTRE)
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('paid plan until', str(res.data['school_type'][0]))
        self.school.refresh_from_db()
        self.assertEqual(self.school.school_type, 'Secondary')

    def test_a_change_that_keeps_the_price_is_allowed(self):
        self.assertEqual(self.patch(school_type='Secondary (JSS & SSS)').status_code, 200)

    def test_allowed_once_the_paid_plan_has_ended(self):
        from datetime import timedelta
        School.objects.filter(pk=self.school.pk).update(access_until=self.today - timedelta(days=1))
        self.assertEqual(self.patch(school_type=TUTORIAL_CENTRE).status_code, 200)
        self.school.refresh_from_db()
        self.assertTrue(is_centre(self.school))

    def test_allowed_when_nothing_was_paid(self):
        School.objects.filter(pk=self.school.pk).update(paid_blocks=0, access_until=None)
        self.assertEqual(self.patch(school_type=TUTORIAL_CENTRE).status_code, 200)

    def test_a_centre_cannot_become_a_school_while_paid_either(self):
        School.objects.filter(pk=self.school.pk).update(school_type=TUTORIAL_CENTRE, paid_blocks=1)
        self.assertEqual(self.patch(school_type='Secondary').status_code, 400)

    def test_the_django_admin_form_blocks_it_too(self):
        from django.forms.models import model_to_dict
        from apps.schools.admin import SchoolAdminForm
        data = {k: v for k, v in model_to_dict(self.school).items() if v is not None}
        data['school_type'] = TUTORIAL_CENTRE
        form = SchoolAdminForm(data=data, instance=self.school)
        self.assertFalse(form.is_valid())
        self.assertIn('school_type', form.errors)
