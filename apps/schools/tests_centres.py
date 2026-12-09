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
