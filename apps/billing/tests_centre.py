"""A tutorial centre pays by the month for a plan that covers up to so many students. No term dates."""
from datetime import date, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.schools.centres import TUTORIAL_CENTRE
from apps.schools.models import School
from apps.students.models import StudentProfile

from .models import Payment
from .services import (
    CENTRE_GRACE_DAYS, CENTRE_PERIOD_DAYS, billing_state, capacity, centre_period, fulfil_payment,
    grace_days, limit_for_blocks, plan_for_students, price_for_blocks, school_billing, status_payload,
)

PAY = '/api/billing/payments/initialize/'


class CentrePlanTests(TestCase):
    def test_the_smallest_plan_that_fits(self):
        expected = {1: 1, 50: 1, 51: 2, 150: 2, 151: 3, 400: 3, 401: None}
        for students, plan in expected.items():
            self.assertEqual(plan_for_students(students), plan, students)

    def test_zero_students_is_refused(self):
        with self.assertRaises(ValueError):
            plan_for_students(0)

    def test_prices_and_limits_are_the_centre_ones(self):
        self.assertEqual([price_for_blocks(n, True) for n in (1, 2, 3)], [10000, 25000, 50000])
        self.assertEqual([limit_for_blocks(n, True) for n in (1, 2, 3)], [50, 150, 400])
        self.assertEqual(price_for_blocks(1), 30000)          # a school is unchanged


class CentreBase(TestCase):
    def setUp(self):
        cache.clear()
        self.centre = School.objects.create(name='Bright', subdomain='bright-c', school_type=TUTORIAL_CENTRE,
                                            status='pending', declared_students=40)
        self.admin = User.objects.create_user(username='a@b.test', email='a@b.test', password='pw12345678',
                                              school=self.centre, role='school_admin')
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def students(self, n):
        for i in range(n):
            user = User.objects.create(username=f'st{i}', school=self.centre, role='student')
            StudentProfile.objects.create(user=user, school=self.centre, student_status='active')


class CentrePeriodTests(CentreBase):
    def test_the_first_month_starts_today_and_includes_the_grace_days(self):
        today = date(2026, 12, 9)
        period = centre_period(self.centre, today)
        self.assertEqual(period['covers_from'], today)
        self.assertEqual(period['ends_on'], today + timedelta(days=CENTRE_PERIOD_DAYS))
        self.assertEqual(period['access_until'], period['ends_on'] + timedelta(days=CENTRE_GRACE_DAYS))

    def test_paying_early_adds_a_month_after_the_current_one(self):
        today = date(2026, 12, 9)
        self.centre.access_until = today + timedelta(days=10 + CENTRE_GRACE_DAYS)   # paid time ends in 10 days
        self.assertEqual(centre_period(self.centre, today)['covers_from'], today + timedelta(days=10))

    def test_paying_late_starts_from_today(self):
        today = date(2026, 12, 9)
        self.centre.access_until = today - timedelta(days=20)
        self.assertEqual(centre_period(self.centre, today)['covers_from'], today)

    def test_a_centre_gets_only_a_few_days_of_grace_not_three_weeks(self):
        access = date(2026, 12, 14)
        self.assertEqual(billing_state(access, date(2026, 12, 8), grace=CENTRE_GRACE_DAYS), 'active')
        self.assertEqual(billing_state(access, date(2026, 12, 10), grace=CENTRE_GRACE_DAYS), 'grace')
        self.assertEqual(billing_state(access, date(2026, 12, 15), grace=CENTRE_GRACE_DAYS), 'lapsed')

    def test_the_billing_check_knows_it_is_a_centre(self):
        info = school_billing(self.centre.pk)
        self.assertTrue(info['centre'])
        self.assertEqual(grace_days(info), CENTRE_GRACE_DAYS)
        other = School.objects.create(name='Q', subdomain='q-c', school_type='Secondary')
        self.assertFalse(school_billing(other.pk)['centre'])


class CentreStatusTests(CentreBase):
    def test_status_shows_plans_and_no_term_dates_are_needed(self):
        data = status_payload(self.centre)
        self.assertTrue(data['centre'])
        self.assertTrue(data['can_pay'])
        self.assertIsNone(data['blocked_reason'])
        self.assertEqual(data['blocks_needed'], 1)                   # 40 students fit Starter
        self.assertEqual(data['price_per_term'], 10000)
        self.assertEqual([p['name'] for p in data['plans']], ['Starter', 'Growth', 'Large'])
        self.assertEqual(data['next_term']['term'], 'Month')

    def test_too_many_students_asks_for_a_custom_plan(self):
        self.centre.declared_students = 500
        data = status_payload(self.centre)
        self.assertFalse(data['can_pay'])
        self.assertEqual(data['blocked_reason'], 'too_large')

    def test_a_school_status_is_unchanged(self):
        school = School.objects.create(name='Q', subdomain='q-d', school_type='Secondary', declared_students=40)
        self.assertFalse(status_payload(school)['centre'])


class CentrePaymentTests(CentreBase):
    def initialise(self, **body):
        self.api.force_authenticate(User.objects.get(pk=self.admin.pk))      # a fresh user, as each real request has
        with patch('apps.billing.paystack.initialize', return_value={'authorization_url': 'https://x'}) as call:
            res = self.api.post(PAY, body, format='json')
        return res, call

    def test_the_first_payment_is_the_plan_price_for_one_month(self):
        res, call = self.initialise(amount=1, students=9999)
        self.assertEqual(res.status_code, 201, res.content)
        payment = Payment.objects.get(reference=res.json()['reference'])
        self.assertEqual(payment.amount, 10000 * 100)
        self.assertEqual((payment.blocks_after, payment.term), (1, 'Month'))
        self.assertEqual(payment.access_until, timezone.localdate() + timedelta(days=CENTRE_PERIOD_DAYS + CENTRE_GRACE_DAYS))
        self.assertEqual(call.call_args.kwargs['amount_kobo'], 10000 * 100)

    def test_a_bigger_centre_pays_for_a_bigger_plan(self):
        self.centre.declared_students = 120
        self.centre.save()
        res, _ = self.initialise()
        self.assertEqual(Payment.objects.get(reference=res.json()['reference']).amount, 25000 * 100)

    def test_a_centre_over_the_largest_plan_is_refused_clearly(self):
        self.centre.declared_students = 900
        self.centre.save()
        res, _ = self.initialise()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json().get('code'), 'too_large')

    def test_a_paid_month_opens_the_centre_and_sets_its_plan(self):
        res, _ = self.initialise()
        payment = Payment.objects.get(reference=res.json()['reference'])
        fulfil_payment(payment, {'status': 'success', 'amount': payment.amount, 'currency': 'NGN',
                                 'reference': payment.reference})
        self.centre.refresh_from_db()
        self.assertEqual(self.centre.paid_blocks, 1)
        self.assertEqual(self.centre.access_until, payment.access_until)
        self.assertEqual(capacity(self.centre)['limit'], 50)

    def test_paying_the_same_month_twice_is_not_flagged_as_a_double_payment(self):
        for _ in range(2):
            res, _call = self.initialise()
            payment = Payment.objects.get(reference=res.json()['reference'])
            fulfil_payment(payment, {'status': 'success', 'amount': payment.amount, 'currency': 'NGN',
                                     'reference': payment.reference})
            payment.refresh_from_db()
            self.assertFalse(payment.note.startswith('REVIEW'), payment.note)
        self.assertEqual(Payment.objects.filter(status='paid').count(), 2)

    def test_upgrading_pays_the_difference_between_plans(self):
        self.initialise()
        payment = Payment.objects.get()
        fulfil_payment(payment, {'status': 'success', 'amount': payment.amount, 'currency': 'NGN',
                                 'reference': payment.reference})
        cache.clear()
        res, _ = self.initialise(kind='upgrade', students=120)
        self.assertEqual(res.status_code, 201, res.content)
        up = Payment.objects.get(reference=res.json()['reference'])
        self.assertEqual((up.kind, up.blocks_after, up.amount), ('upgrade', 2, 15000 * 100))

    @override_settings(BILLING_ENFORCE=True)
    def test_a_centre_that_has_not_paid_gets_the_centre_message(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        token = RefreshToken.for_user(self.admin).access_token
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        res = client.get('/api/students/')
        self.assertEqual(res.status_code, 402)
        self.assertIn('centre', res.json().get('detail', res.json().get('message', '')).lower())
