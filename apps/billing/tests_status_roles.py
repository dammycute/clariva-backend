"""What the billing status shows each kind of person: money details stay with the school's leaders."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.schools.models import School

MONEY_FIELDS = ('paid_blocks', 'price_per_block', 'price_per_term', 'declared_students', 'quote_students', 'students')


class StatusByRoleTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.objects.create(name='Status School', subdomain='statusschool')
        cls.people = {role: User.objects.create_user(username=f'st-{role}', email=f'st-{role}@example.test',
                                                     password='Tst-pass-12345!', role=role, school=cls.school)
                      for role in ('school_admin', 'teacher', 'student', 'parent')}

    def status(self, role):
        client = APIClient()
        client.force_authenticate(self.people[role])
        return client.get('/api/billing/status/')

    def test_a_student_or_parent_gets_the_state_but_no_money_details(self):
        for role in ('student', 'parent'):
            res = self.status(role)
            self.assertEqual(res.status_code, 200, role)
            self.assertIn('state', res.data)
            for field in MONEY_FIELDS:
                self.assertNotIn(field, res.data, f'{role} sees {field}')

    def test_the_school_admin_still_sees_everything(self):
        res = self.status('school_admin')
        for field in MONEY_FIELDS:
            self.assertIn(field, res.data)
