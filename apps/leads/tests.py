import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User

from .models import DemoRequest

URL = '/api/leads/demo/'
GOOD = {'name': 'Ngozi Bello', 'school_name': 'Queens College', 'role': 'principal',
        'phone': '0803 123 4567', 'email': 'ngozi@example.com', 'students': 240, 'message': 'We want to see CBT.'}
MAIL = dict(RESEND_API_KEY='re_test', DEMO_NOTIFY_EMAIL='owner@example.com', DEMO_FROM_EMAIL='Clarriva <onboarding@resend.dev>')


class DemoRequestTest(TestCase):
    def setUp(self):
        cache.clear()                              # the rate limit counts across tests otherwise

    def post(self, data, **extra):
        return APIClient().post(URL, data, format='json', **extra)

    def test_a_request_is_saved(self):
        res = self.post(GOOD)
        self.assertEqual(res.status_code, 201)
        lead = DemoRequest.objects.get()
        self.assertEqual((lead.school_name, lead.students, lead.phone), ('Queens College', 240, '0803 123 4567'))

    def test_email_and_students_are_optional(self):
        res = self.post({'name': 'A', 'school_name': 'B', 'phone': '07066752449'})
        self.assertEqual(res.status_code, 201)

    def test_bad_input_is_refused(self):
        for bad in ({**GOOD, 'phone': 'abc'}, {**GOOD, 'email': 'nope'}, {**GOOD, 'name': ''}, {**GOOD, 'students': 0},
                    {**GOOD, 'role': 'hacker'}):
            self.assertEqual(self.post(bad).status_code, 400, bad)
        self.assertEqual(DemoRequest.objects.count(), 0)

    def test_a_filled_bot_trap_looks_successful_but_saves_nothing(self):
        self.assertEqual(self.post({**GOOD, 'website': 'http://spam.example'}).status_code, 201)
        self.assertEqual(DemoRequest.objects.count(), 0)

    def test_a_stale_sign_in_header_does_not_block_the_public_form(self):
        res = self.post(GOOD, HTTP_AUTHORIZATION='Bearer not-a-real-token')
        self.assertEqual(res.status_code, 201)

    @override_settings(DEMO_NOTIFY_EMAIL='owner@example.com')
    def test_the_owner_is_emailed_with_a_reply_to_the_enquirer(self):
        from apps.messaging import send as sending
        sending.OUTBOX.clear()
        self.post(GOOD)
        mail = [m for m in sending.OUTBOX if m['to'] == 'owner@example.com'][0]
        self.assertEqual(mail['reply_to'], 'ngozi@example.com')
        self.assertIn('Queens College', mail['subject'])
        self.assertIn('0803 123 4567', mail['text'])
        self.assertTrue(DemoRequest.objects.get().emailed)

    @override_settings(DEMO_NOTIFY_EMAIL='owner@example.com')
    def test_a_failing_email_does_not_lose_the_request(self):
        with mock.patch('apps.messaging.send._deliver', side_effect=OSError('down')):
            res = self.post(GOOD)
        self.assertEqual(res.status_code, 201)
        self.assertFalse(DemoRequest.objects.get().emailed)

    @override_settings(MESSAGING_BACKEND='resend', RESEND_API_KEY='', DEMO_NOTIFY_EMAIL='')
    def test_without_email_settings_nothing_is_sent(self):
        with mock.patch('apps.base.mail.urlopen') as sent:
            self.assertEqual(self.post(GOOD).status_code, 201)
        sent.assert_not_called()

    @override_settings(DEMO_NOTIFY_EMAIL='')
    def test_platform_admins_are_emailed_when_no_address_is_configured(self):
        from apps.messaging import send as sending
        sending.OUTBOX.clear()
        User.objects.create_user(username='owner', email='owner@example.com',
                                 password='owner-pass-1', role='super_admin')
        self.assertEqual(self.post(GOOD).status_code, 201)
        self.assertIn('owner@example.com', [m['to'] for m in sending.OUTBOX])
        self.assertTrue(DemoRequest.objects.get().emailed)

    def test_a_sixth_request_in_an_hour_is_refused(self):
        codes = [self.post(GOOD).status_code for _ in range(6)]
        self.assertEqual(codes, [201] * 5 + [429])
