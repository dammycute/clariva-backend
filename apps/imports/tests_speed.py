from django.test import TestCase

from apps.classes.models import Class
from apps.fees.models import FeeInvoice, FeeInvoiceItem, FeeItem
from apps.fees.services import FeeService
from apps.schools.models import School
from apps.students.serializers import next_admission_no, next_admission_nos


class SpeedHelpers(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Speed School', subdomain='speed', current_academic_year='2026/2027')

    def test_admission_numbers_match_one_at_a_time(self):
        nos = next_admission_nos(self.school, 3)
        self.assertEqual(nos[0], next_admission_no(self.school))
        self.assertEqual(len(set(nos)), 3)

    def test_batch_billing_matches_one_by_one(self):
        from apps.accounts.models import User
        from apps.students.models import StudentProfile
        cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A')
        FeeItem.objects.create(school=self.school, name='Tuition', amount=50000, year_group='JSS1', term='1st Term',
                               academic_year='2026/2027', is_mandatory=True)
        users = []
        for i in range(3):
            u = User.objects.create_user(username=f'u{i}', password='x', role='student', school=self.school)
            StudentProfile.objects.create(user=u, school=self.school, admission_no=f'S/{i}', class_group=cls)
            users.append(u)
        FeeInvoice.objects.all().delete()
        FeeService.invoice_students(users)
        self.assertEqual(FeeInvoice.objects.count(), 3)
        self.assertEqual(FeeInvoiceItem.objects.count(), 3)
        FeeService.invoice_students(users)                      # safe to repeat
        self.assertEqual(FeeInvoiceItem.objects.count(), 3)
