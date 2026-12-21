"""Forged, old, altered and repeated Paystack deliveries. Only a fresh, correctly signed one settles a payment."""
import json
from datetime import date, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.schools.models import School
from . import paystack
from .models import Payment

SECRET = 'sk_test_attack'
SIGNING = 'whsec_attack'
REF = 'CLV-9-attack'


@override_settings(PAYSTACK_SIGNING_SECRET=SIGNING, PAYSTACK_SECRET_KEY=SECRET)
class WebhookAttackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Attack School', subdomain='attackschool', status='pending')
        self.payment = Payment.objects.create(
            school=self.school, reference=REF, kind='new', amount=30000 * 100, blocks_after=1,
            students_at_payment=55, academic_year='2026/2027', term='1st Term',
            covers_from=date(2026, 9, 8), access_until=date(2027, 1, 26))
        self.body = json.dumps({'event': 'charge.success', 'data': {'reference': REF}})
        self.client = APIClient()

    def send(self, body, signature=None, legacy=None):
        extra = {}
        if signature:
            extra['HTTP_PAYSTACK_SIGNATURE'] = signature
        if legacy:
            extra['HTTP_X_PAYSTACK_SIGNATURE'] = legacy
        return self.client.post('/api/billing/webhook/', data=body, content_type='application/json', **extra)

    def paid_ok(self, amount=30000 * 100, currency='NGN', status='success'):
        return {'status': status, 'amount': amount, 'currency': currency, 'reference': REF}

    def assert_unpaid(self):
        self.payment.refresh_from_db()
        self.school.refresh_from_db()
        self.assertEqual(self.payment.status, 'pending')
        self.assertNotEqual(self.school.status, 'active')

    def test_no_signature_at_all_is_refused(self):
        self.assertEqual(self.send(self.body).status_code, 401)
        self.assert_unpaid()

    def test_a_signature_made_with_the_wrong_secret_is_refused(self):
        sig = paystack.signing_timestamp('some-other-secret', self.body.encode())
        self.assertEqual(self.send(self.body, sig).status_code, 401)
        self.assertEqual(self.send(self.body, legacy=paystack.legacy_signature('some-other-secret', self.body.encode())).status_code, 401)
        self.assert_unpaid()

    def test_an_old_delivery_is_refused_even_with_a_valid_signature(self):
        old = timezone.now() - timedelta(hours=2)
        sig = paystack.signing_timestamp(SIGNING, self.body.encode(), at=old)
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok()):
            self.assertEqual(self.send(self.body, sig).status_code, 401)
        self.assert_unpaid()

    def test_a_changed_body_does_not_match_the_signature(self):
        sig = paystack.signing_timestamp(SIGNING, self.body.encode())
        other = json.dumps({'event': 'charge.success', 'data': {'reference': REF, 'amount': 1}})
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok()):
            self.assertEqual(self.send(other, sig).status_code, 401)
        self.assert_unpaid()

    def test_a_signed_delivery_still_needs_paystack_to_confirm_the_right_amount(self):
        sig = paystack.signing_timestamp(SIGNING, self.body.encode())
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok(amount=100)):
            self.assertEqual(self.send(self.body, sig).status_code, 409)
        self.assert_unpaid()
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok(currency='USD')):
            self.assertEqual(self.send(self.body, sig).status_code, 409)
        self.assert_unpaid()
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok(status='failed')):
            self.assertEqual(self.send(self.body, sig).status_code, 409)
        self.assert_unpaid()

    def test_a_replayed_delivery_does_not_add_cover_twice(self):
        with patch('apps.billing.paystack.verify', return_value=self.paid_ok()):
            self.send(self.body, paystack.signing_timestamp(SIGNING, self.body.encode()))
            self.school.refresh_from_db()
            first = (self.school.paid_blocks, self.school.access_until)
            for _ in range(3):
                again = self.send(self.body, paystack.signing_timestamp(SIGNING, self.body.encode()))
                self.assertTrue(again.json().get('duplicate'))
        self.school.refresh_from_db()
        self.assertEqual((self.school.paid_blocks, self.school.access_until), first)
        self.assertEqual(Payment.objects.filter(status='paid').count(), 1)

    def test_an_unknown_reference_changes_nothing(self):
        body = json.dumps({'event': 'charge.success', 'data': {'reference': 'CLV-0-nothing'}})
        res = self.send(body, paystack.signing_timestamp(SIGNING, body.encode()))
        self.assertEqual(res.json().get('status'), 'unknown reference')
        self.assert_unpaid()

    def test_a_blank_secret_never_lets_an_unsigned_call_through(self):
        with override_settings(PAYSTACK_SIGNING_SECRET='', PAYSTACK_SECRET_KEY=''):
            self.assertEqual(self.send(self.body, 't=1,v1=' + 'a' * 128).status_code, 401)
            self.assertEqual(self.send(self.body, legacy='').status_code, 401)
        self.assert_unpaid()
