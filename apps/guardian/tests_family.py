"""Plan S15: families see released report cards and their payment history, and nothing else."""
import uuid
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import ReportCard
from apps.fees import payments
from apps.fees.models import FeeInvoice
from apps.guardian.models import GuardianStudent
from apps.schools.models import School
from apps.students.models import StudentProfile


def person(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school,
                                    first_name=email.split('@')[0].title(), last_name='Test')


class Base(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Family School', subdomain='family-a')
        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.admin = person('admin@f.test', 'school_admin', self.school)
        self.mum = person('mum@f.test', 'parent', self.school)
        self.other_mum = person('other@f.test', 'parent', self.school)
        self.ada = self.child('ada@f.test', 'F-1', self.mum)
        self.bayo = self.child('bayo@f.test', 'F-2', self.other_mum)
        self.api = APIClient()

    def child(self, email, adm, parent):
        user = person(email, 'student', self.school)
        StudentProfile.objects.create(user=user, school=self.school, admission_no=adm, class_group=self.cls)
        GuardianStudent.objects.create(guardian=parent, student=user)
        return user

    def card(self, student, term='1st Term', released=True, **extra):
        return ReportCard.objects.create(
            school=self.school, student=student, term=term, academic_year='2026/2027', is_released=released,
            released_at=timezone.now() if released else None, average=Decimal('71.50'), total_score=Decimal('143'),
            total_possible=Decimal('200'), class_rank=2,
            grades=[{'subject': 'Maths', 'scores': {'ca1': 8.0, 'ca2': 9.0, 'assignment': None, 'exam': 55.0}, 'total': 72.0, 'grade': 'A'}],
            **extra)

    def get(self, who, path):
        self.api.force_authenticate(who)
        return self.api.get(path)


class ReportCardsTest(Base):
    def test_a_parent_sees_only_released_cards_of_their_own_child(self):
        self.card(self.ada, '1st Term')
        self.card(self.ada, '2nd Term', released=False)
        self.card(self.bayo, '1st Term')
        res = self.get(self.mum, f'/api/portal/report-cards/?child={self.ada.id}')
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual([c['term'] for c in body['cards']], ['1st Term'])
        self.assertEqual((body['student']['full_name'], body['school']), ('Ada Test', 'Family School'))
        self.assertEqual(body['cards'][0]['grades'][0]['subject'], 'Maths')

    def test_a_parent_cannot_ask_for_a_child_that_is_not_theirs(self):
        self.card(self.bayo)
        res = self.get(self.mum, f'/api/portal/report-cards/?child={self.bayo.id}')
        self.assertEqual(res.status_code, 404)
        self.assertNotIn('Bayo', res.content.decode())

    def test_a_bad_child_id_is_not_found_not_an_error(self):
        self.assertEqual(self.get(self.mum, '/api/portal/report-cards/?child=not-an-id').status_code, 404)
        self.assertEqual(self.get(self.mum, f'/api/portal/report-cards/?child={uuid.uuid4()}').status_code, 404)

    def test_a_parent_with_one_child_does_not_have_to_name_them(self):
        self.card(self.ada)
        self.assertEqual(len(self.get(self.mum, '/api/portal/report-cards/').json()['cards']), 1)

    def test_a_parent_with_two_children_must_name_one(self):
        GuardianStudent.objects.create(guardian=self.mum, student=self.bayo)
        self.assertEqual(self.get(self.mum, '/api/portal/report-cards/').status_code, 404)

    def test_a_student_sees_only_their_own_released_cards_and_the_child_parameter_is_ignored(self):
        self.card(self.ada, '1st Term')
        self.card(self.ada, '2nd Term', released=False)
        self.card(self.bayo, '1st Term')
        res = self.get(self.ada, f'/api/portal/report-cards/?child={self.bayo.id}')
        self.assertEqual([c['term'] for c in res.json()['cards']], ['1st Term'])
        self.assertEqual(res.json()['student']['full_name'], 'Ada Test')

    def test_staff_and_other_roles_get_nothing_here(self):
        self.assertEqual(self.get(self.admin, '/api/portal/report-cards/').status_code, 404)

    def test_a_signed_out_request_is_refused(self):
        self.assertIn(APIClient().get('/api/portal/report-cards/').status_code, (401, 403))

    def test_a_card_of_a_child_who_moved_school_is_not_shown(self):
        other = School.objects.create(name='Elsewhere', subdomain='family-b')
        card = self.card(self.ada)
        ReportCard.objects.filter(pk=card.pk).update(school=other)
        self.assertEqual(self.get(self.mum, f'/api/portal/report-cards/?child={self.ada.id}').json()['cards'], [])


class PaymentsTest(Base):
    def bill(self, student, due=50000):
        return FeeInvoice.objects.create(school=self.school, student=student, amount_due=Decimal(due), status='unpaid')

    def pay(self, invoice, amount, method='cash', reference='REF-1'):
        payment, _ = payments.record_payment(invoice.pk, str(amount), method, reference, self.admin, str(uuid.uuid4()))
        return payment

    def test_a_parent_sees_bills_and_payments_with_what_a_receipt_needs(self):
        invoice = self.bill(self.ada)
        payment = self.pay(invoice, 20000)
        res = self.get(self.mum, f'/api/portal/payments/?child={self.ada.id}')
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        row = body['invoices'][0]
        self.assertEqual((row['amount_due'], row['amount_paid'], row['balance']), (50000.0, 20000.0, 30000.0))
        self.assertEqual(row['payments'][0]['id'], str(payment.id))
        self.assertEqual((row['payments'][0]['method'], row['payments'][0]['reference']), ('cash', 'REF-1'))
        self.assertEqual((body['school'], body['student']['admission_no']), ('Family School', 'F-1'))

    def test_a_reversed_payment_is_shown_as_reversed_with_its_reversal(self):
        invoice = self.bill(self.ada)
        payment = self.pay(invoice, 20000)
        payments.reverse_payment(invoice.pk, str(payment.pk), 'Entered by mistake', self.admin, str(uuid.uuid4()))
        rows = self.get(self.mum, f'/api/portal/payments/?child={self.ada.id}').json()['invoices'][0]['payments']
        self.assertEqual(sorted(r['kind'] for r in rows), ['payment', 'reversal'])
        self.assertTrue([r for r in rows if r['kind'] == 'payment'][0]['reversed'])

    def test_a_parent_cannot_see_another_familys_bills(self):
        self.pay(self.bill(self.bayo), 1000)
        res = self.get(self.mum, f'/api/portal/payments/?child={self.bayo.id}')
        self.assertEqual(res.status_code, 404)

    def test_students_and_staff_do_not_get_payment_history_here(self):
        self.assertEqual(self.get(self.ada, '/api/portal/payments/').status_code, 404)
        self.assertEqual(self.get(self.admin, '/api/portal/payments/').status_code, 404)

    def test_the_reason_a_payment_was_reversed_is_not_shown_to_families(self):
        invoice = self.bill(self.ada)
        payment = self.pay(invoice, 1000)
        payments.reverse_payment(invoice.pk, str(payment.pk), 'Staff note: cheque bounced', self.admin, str(uuid.uuid4()))
        self.assertNotIn('cheque bounced', self.get(self.mum, f'/api/portal/payments/?child={self.ada.id}').content.decode())
        self.assertNotIn('recorded_by', self.get(self.mum, f'/api/portal/payments/?child={self.ada.id}').content.decode())


class ParentStillShutOutOfSchoolRecordsTest(Base):
    def test_the_new_addresses_did_not_open_anything_else(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        token = RefreshToken.for_user(self.mum).access_token       # a real token, so the parent path rule applies
        self.api.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(self.api.get('/api/portal/children/').status_code, 200)
        self.card(self.ada)
        self.assertEqual(self.api.get(f'/api/portal/report-cards/?child={self.ada.id}').status_code, 200)
        self.assertEqual(self.api.get(f'/api/portal/payments/?child={self.ada.id}').status_code, 200)
        for path in ('/api/results/report-cards/', '/api/fees/invoices/', '/api/students/', '/api/grades/'):
            self.assertEqual(self.api.get(path).status_code, 403, path)
