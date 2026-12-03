"""When an email does not go, the reason is kept, so it can be fixed instead of guessed at."""
import io
import json
from unittest import mock
from urllib.error import HTTPError

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.base.mail import send_email_detailed
from apps.messaging.models import MessageLog
from apps.messaging.send import send_message
from apps.schools.models import School


def refused(code, message):
    return HTTPError('https://api.resend.com/emails', code, 'refused', {}, io.BytesIO(json.dumps({'message': message}).encode()))


class EmailReasonTest(TestCase):

    def test_no_key_says_so(self):
        with override_settings(RESEND_API_KEY=''):
            self.assertEqual(send_email_detailed('a@gmail.com', 's', 't'), (False, 'no_api_key'))

    def test_a_refusal_keeps_what_resend_said_and_never_the_key(self):
        with override_settings(RESEND_API_KEY='re_secret_key'), \
                mock.patch('apps.base.mail.urlopen', side_effect=refused(403, 'You can only send testing emails to your own address')):
            sent, why = send_email_detailed('a@gmail.com', 's', 't')
        self.assertFalse(sent)
        self.assertTrue(why.startswith('http_403: You can only send testing emails'))
        self.assertNotIn('re_secret_key', why)

    def test_a_timeout_is_named(self):
        with override_settings(RESEND_API_KEY='k'), mock.patch('apps.base.mail.urlopen', side_effect=TimeoutError()):
            self.assertEqual(send_email_detailed('a@gmail.com', 's', 't'), (False, 'timeouterror'))

    @override_settings(MESSAGING_BACKEND='resend')
    def test_a_failed_message_is_logged_with_its_reason(self):
        school = School.objects.create(name='Queens', subdomain='queens-mail')
        with override_settings(RESEND_API_KEY='k'), \
                mock.patch('apps.base.mail.urlopen', side_effect=refused(403, 'The domain is not verified')):
            status = send_message('A1', 'owner@gmail.com', {'code': '123456', 'minutes': '10', 'first_name': 'Ada'}, school=school)
        self.assertEqual(status, 'failed')
        row = MessageLog.objects.filter(status='failed').first()
        self.assertIn('http_403', row.reason)
        self.assertIn('not verified', row.reason)

    @override_settings(MESSAGING_BACKEND='resend', RESEND_API_KEY='', BILLING_FROM_EMAIL='')
    def test_the_check_command_reports_the_setup_and_the_failures(self):
        MessageLog.objects.create(kind='A1', channel='email', to_masked='o***@gmail.com', status='failed', reason='no_api_key')
        out = io.StringIO()
        call_command('email_check', stdout=out)
        text = out.getvalue()
        self.assertIn('NO - nothing can be sent', text)
        self.assertIn('resend.dev is Resend', text)
        self.assertIn('no_api_key', text)
