"""Platform admin reset of a school owner's forgotten password (owner decision D13)."""
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.schools.models import School


def make(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='Old-pass-12345',
                                    role=role, school=school)


class OwnerPasswordResetTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='reset-a')
        self.other = School.objects.create(name='B', subdomain='reset-b')
        self.owner = make('owner@a.test', 'school_admin', self.school)
        self.platform = make('root@x.test', 'super_admin')
        self.client = APIClient()
        self.client.force_authenticate(self.platform)
        self.url = f'/api/schools/{self.school.id}/reset_owner_password/'

    def call(self, **body):
        return self.client.post(self.url, {'email': 'owner@a.test', **body}, format='json')

    def test_platform_admin_resets_and_owner_must_choose_a_new_password(self):
        token = RefreshToken.for_user(self.owner)
        res = self.call()
        self.assertEqual(res.status_code, 200, res.content)
        password = res.json()['password']
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password(password))
        self.assertFalse(self.owner.check_password('Old-pass-12345'))
        self.assertTrue(self.owner.must_change_password)
        self.assertTrue(BlacklistedToken.objects.filter(
            token__jti=token['jti']).exists())

    def test_the_email_must_match_an_admin_of_that_school(self):
        self.assertEqual(self.call(email='nobody@a.test').status_code, 404)
        outsider = make('owner@b.test', 'school_admin', self.other)
        self.assertEqual(self.call(email=outsider.email).status_code, 404)
        teacher = make('t@a.test', 'teacher', self.school)
        self.assertEqual(self.call(email=teacher.email).status_code, 404)

    def test_only_the_platform_admin_may_use_it(self):
        for user in (self.owner, make('p@a.test', 'principal', self.school),
                     make('o@a.test', 'admin_officer', self.school)):
            self.client.force_authenticate(user)
            self.assertEqual(self.call().status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.call().status_code, (401, 403))
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password('Old-pass-12345'))
