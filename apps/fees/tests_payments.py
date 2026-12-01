"""P0-08: money is added by the server, once, and never edited away (owner rule R6)."""
import io
import threading
import uuid
from decimal import Decimal
from unittest import skipUnless

from django.core.cache import cache
from django.core.management import call_command
from django.db import connection, connections
from django.db.models import RestrictedError
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.fees.models import FeeInvoice, FeeInvoiceItem, FeeItem, FeePayment
from apps.fees.services import FeeService
from apps.schools.models import School
from apps.students.models import StudentProfile


def user(name, role, school):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password='x-Strong-pass-1',
                                    role=role, school=school)


class Setup:
    def build(self):
        cache.clear()
        self.school = School.objects.create(name='Money', subdomain='money-a')
        self.bursar = user('bursar', 'bursary', self.school)
        self.admin = user('admin', 'school_admin', self.school)
        self.cls = Class.objects.create(school=self.school, name='F1', year_group='JSS1')
        self.student = user('pupil', 'student', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='F-1', class_group=self.cls)
        self.invoice = FeeInvoice.objects.create(school=self.school, student=self.student,
                                                 amount_due=Decimal('1000.00'))

    def api(self, who=None):
        client = APIClient()
        client.force_authenticate(who or self.bursar)
        return client

    def pay(self, amount, key=None, who=None, invoice=None, **extra):
        return self.api(who).post(f'/api/fees/invoices/{(invoice or self.invoice).id}/record_payment/', {
            'amount': amount, 'method': 'Cash', 'request_key': str(key or uuid.uuid4()), **extra}, format='json')

    def fresh(self):
        return FeeInvoice.objects.get(pk=self.invoice.pk)


class RecordPaymentTest(Setup, TestCase):
    def setUp(self):
        self.build()

    def test_two_payments_from_two_stale_screens_add_up(self):
        self.assertEqual(self.pay('300').status_code, 201)
        self.assertEqual(self.pay('400').status_code, 201)
        row = self.fresh()
        self.assertEqual((row.amount_paid, row.status), (Decimal('700.00'), 'partial'))
        self.assertEqual(FeePayment.objects.count(), 2)

    def test_the_same_request_counts_once(self):
        key = uuid.uuid4()
        first, again = self.pay('300', key=key), self.pay('300', key=key)
        self.assertEqual((first.status_code, again.status_code), (201, 200), again.content)
        self.assertEqual(self.fresh().amount_paid, Decimal('300.00'))
        self.assertEqual(FeePayment.objects.count(), 1)

    def test_a_reused_key_with_another_amount_is_refused(self):
        key = uuid.uuid4()
        self.pay('300', key=key)
        self.assertEqual(self.pay('500', key=key).status_code, 409)
        self.assertEqual(self.fresh().amount_paid, Decimal('300.00'))

    def test_paying_the_balance_marks_it_paid_with_who_and_how(self):
        self.pay('1000', reference='TRF-9')
        row = self.fresh()
        self.assertEqual((row.status, row.payment_method, row.payment_ref), ('paid', 'Cash', 'TRF-9'))
        self.assertIsNotNone(row.paid_at)
        self.assertEqual(FeePayment.objects.get().recorded_by, self.bursar)

    def test_bad_amounts_are_refused(self):
        for amount in ('0', '-500', '1000.01', '999999', 'abc', '10.005', 'NaN', 'Infinity', ''):
            with self.subTest(amount=amount):
                self.assertEqual(self.pay(amount).status_code, 400)
        self.assertEqual(self.fresh().amount_paid, 0)
        self.assertFalse(FeePayment.objects.exists())

    def test_a_request_key_is_required(self):
        res = self.api().post(f'/api/fees/invoices/{self.invoice.id}/record_payment/',
                              {'amount': '5', 'method': 'Cash'}, format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_only_the_bursar_records(self):
        for who in (self.admin, user('principal', 'principal', self.school), self.student):
            with self.subTest(role=who.role):
                self.assertEqual(self.pay('10', who=who).status_code, 403)

    def test_another_schools_bursar_cannot_reach_the_bill(self):
        other = School.objects.create(name='Other', subdomain='money-b')
        self.assertEqual(self.pay('10', who=user('stranger', 'bursary', other)).status_code, 404)

    def test_invoice_lines_follow_the_total(self):
        lines = [FeeInvoiceItem.objects.create(invoice=self.invoice, amount_due=Decimal(a)) for a in ('600', '400')]
        self.pay('700')
        paid = sorted(FeeInvoiceItem.objects.filter(pk__in=[l.pk for l in lines]).values_list('amount_paid', flat=True))
        self.assertEqual(sum(paid), Decimal('700.00'))
        for line in FeeInvoiceItem.objects.all():
            self.assertLessEqual(line.amount_paid, line.amount_due)

    def test_the_history_is_listed(self):
        self.pay('100')
        res = self.api(self.admin).get(f'/api/fees/invoices/{self.invoice.id}/payments/')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([(p['kind'], p['amount'], p['reversed']) for p in res.json()],
                         [('payment', '100.00', False)])


class ReversalTest(Setup, TestCase):
    def setUp(self):
        self.build()
        self.pay('300')
        self.pay('200')
        self.first = FeePayment.objects.get(amount=Decimal('300'))

    def reverse(self, payment, reason='Entered twice', who=None, key=None):
        return self.api(who).post(f'/api/fees/invoices/{self.invoice.id}/reverse_payment/', {
            'payment': str(payment.pk), 'reason': reason, 'request_key': str(key or uuid.uuid4())}, format='json')

    def test_a_reversal_adds_a_row_and_lowers_the_total(self):
        res = self.reverse(self.first)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((self.fresh().amount_paid, self.fresh().status), (Decimal('200.00'), 'partial'))
        self.assertEqual(FeePayment.objects.count(), 3)
        self.first.refresh_from_db()
        self.assertEqual((self.first.amount, self.first.kind), (Decimal('300.00'), 'payment'))   # untouched

    def test_a_payment_reverses_once_and_a_reversal_never(self):
        self.reverse(self.first)
        self.assertEqual(self.reverse(self.first).status_code, 400)
        self.assertEqual(self.reverse(FeePayment.objects.get(kind='reversal')).status_code, 400)
        self.assertEqual(self.fresh().amount_paid, Decimal('200.00'))

    def test_a_reason_is_required_and_only_the_bursar(self):
        self.assertEqual(self.reverse(self.first, reason='  ').status_code, 400)
        self.assertEqual(self.reverse(self.first, who=self.admin).status_code, 403)

    def test_a_payment_of_another_bill_is_refused(self):
        other = FeeInvoice.objects.create(school=self.school, student=self.student, amount_due=Decimal('50'))
        self.pay('50', invoice=other)
        theirs = FeePayment.objects.get(invoice=other)
        self.assertEqual(self.reverse(theirs).status_code, 400)


class NoOtherWayToChangeMoneyTest(Setup, TestCase):
    def setUp(self):
        self.build()

    def patch(self, **body):
        return self.api().patch(f'/api/fees/invoices/{self.invoice.id}/', body, format='json')

    def test_editing_cannot_set_money_fields(self):
        for body in ({'amount_paid': '999999'}, {'amount_paid': '-500'}, {'status': 'paid'},
                     {'payment_method': 'Cash'}, {'payment_ref': 'x'}, {'paid_at': '2026-01-01T00:00:00Z'}):
            with self.subTest(body=body):
                self.assertEqual(self.patch(**body).status_code, 400)
        row = self.fresh()
        self.assertEqual((row.amount_paid, row.status), (0, 'unpaid'))

    def test_a_new_bill_cannot_start_paid(self):
        base = {'student': str(self.student.id), 'amount_due': '100'}
        for extra in ({'amount_paid': '100'}, {'status': 'paid'},
                      {'items': [{'amount_due': '100', 'amount_paid': '100'}]}):
            with self.subTest(extra=extra):
                self.assertEqual(self.api().post('/api/fees/invoices/', {**base, **extra}, format='json').status_code, 400)
        ok = self.api().post('/api/fees/invoices/', {**base, 'amount_paid': 0, 'status': 'unpaid'}, format='json')
        self.assertEqual(ok.status_code, 201, ok.content)

    def test_the_amount_owed_must_be_sensible(self):
        self.pay('600')
        for amount in ('599.99', '0', '-1'):
            with self.subTest(amount=amount):
                self.assertEqual(self.patch(amount_due=amount).status_code, 400)
        self.assertEqual(self.patch(amount_due='600').status_code, 200)
        self.assertEqual(self.fresh().status, 'paid')

    def test_a_bill_with_money_cannot_move_to_another_student(self):
        self.pay('10')
        other = user('other', 'student', self.school)
        self.assertEqual(self.patch(student=str(other.id)).status_code, 400)

    def test_paid_or_once_paid_bills_cannot_be_deleted(self):
        self.pay('1000')
        self.assertEqual(self.api().delete(f'/api/fees/invoices/{self.invoice.id}/').status_code, 409)
        payment = FeePayment.objects.get()
        self.api().post(f'/api/fees/invoices/{self.invoice.id}/reverse_payment/',
                        {'payment': str(payment.pk), 'reason': 'r', 'request_key': str(uuid.uuid4())}, format='json')
        self.assertEqual(self.fresh().amount_paid, 0)
        self.assertEqual(self.api().delete(f'/api/fees/invoices/{self.invoice.id}/').status_code, 409)

    def test_an_old_bill_with_money_but_no_rows_cannot_be_deleted(self):
        FeeInvoice.objects.filter(pk=self.invoice.pk).update(amount_paid=Decimal('5'), status='partial')
        self.assertEqual(self.api().delete(f'/api/fees/invoices/{self.invoice.id}/').status_code, 409)

    def test_an_unpaid_bill_can_still_be_deleted(self):
        self.assertEqual(self.api().delete(f'/api/fees/invoices/{self.invoice.id}/').status_code, 204)

    def test_deleting_the_student_does_not_wipe_payment_history(self):
        self.pay('10')
        with self.assertRaises(RestrictedError):
            self.student.delete()
        self.assertTrue(FeePayment.objects.exists())

    def test_deleting_a_fee_keeps_bills_that_have_history(self):
        fee = FeeItem.objects.create(school=self.school, name='Levy', amount=Decimal('1000'))
        FeeInvoice.objects.filter(pk=self.invoice.pk).update(fee_item=fee)
        self.pay('10')
        payment = FeePayment.objects.get()
        self.api().post(f'/api/fees/invoices/{self.invoice.id}/reverse_payment/',
                        {'payment': str(payment.pk), 'reason': 'r', 'request_key': str(uuid.uuid4())}, format='json')
        res = self.api().delete(f'/api/fees/items/{fee.id}/?with_invoices=true')
        self.assertEqual(res.status_code, 409, res.content)
        self.assertEqual(FeeService.merge_open_invoices(self.school, apply=True)['invoices_removed'], 0)

    def test_money_recorded_before_the_list_still_counts(self):
        FeeInvoice.objects.filter(pk=self.invoice.pk).update(amount_paid=Decimal('250'), status='partial')
        self.assertEqual(self.pay('800').status_code, 400)
        self.assertEqual(self.pay('750').status_code, 201)
        self.assertEqual((self.fresh().amount_paid, self.fresh().status), (Decimal('1000.00'), 'paid'))


class ReportTest(Setup, TestCase):
    def setUp(self):
        self.build()

    def test_odd_old_records_are_counted_and_left_alone(self):
        FeeInvoice.objects.filter(pk=self.invoice.pk).update(amount_paid=Decimal('2000'), status='unpaid')
        out = io.StringIO()
        call_command('report_fee_records', stdout=out)
        text = out.getvalue()
        for line in ('paid more than owed: 1', 'status does not match the money: 1',
                     'money recorded before the payments list: 1'):
            self.assertIn(line, text)
        self.assertEqual(self.fresh().amount_paid, Decimal('2000.00'))


@skipUnless(connection.vendor == 'postgresql', 'row locks can only be proved on Postgres')
class SimultaneousPaymentsTest(Setup, TransactionTestCase):
    def setUp(self):
        self.build()

    def run_together(self, jobs):
        barrier, results = threading.Barrier(len(jobs)), []

        def work(job):
            try:
                barrier.wait()
                results.append(job().status_code)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=work, args=(job,)) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return sorted(results)

    def test_payments_at_the_same_moment_all_count(self):
        codes = self.run_together([lambda: self.pay('100') for _ in range(8)])
        self.assertEqual(codes, [201] * 8)
        self.assertEqual(self.fresh().amount_paid, Decimal('800.00'))

    def test_they_cannot_overpay_together(self):
        codes = self.run_together([lambda: self.pay('600') for _ in range(4)])
        self.assertEqual(codes, [201, 400, 400, 400])
        self.assertEqual(self.fresh().amount_paid, Decimal('600.00'))

    def test_one_request_sent_many_times_at_once_counts_once(self):
        key = uuid.uuid4()
        codes = self.run_together([lambda: self.pay('100', key=key) for _ in range(6)])
        self.assertEqual(codes, [200] * 5 + [201])
        self.assertEqual(self.fresh().amount_paid, Decimal('100.00'))
