"""Tests for the review fixes: guesses across codes, odd signature headers, inactive invitees."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.messaging.codes import check_code, issue_code
from apps.messaging.models import OneTimeCode
from apps.messaging.views import valid_signature


class CodeTriesTest(TestCase):
    def test_a_new_code_does_not_reset_the_guess_count(self):
        target = 'a@example.com'
        first, _ = issue_code('reset_password', target)
        for _ in range(5):
            check_code('reset_password', target, '000000' if first != '000000' else '111111')
        # Ask again after the wait: the old guesses still count against this target.
        OneTimeCode.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        second, reason = issue_code('reset_password', target)
        self.assertEqual(reason, '')
        wrong = '000000' if second != '000000' else '111111'
        for _ in range(5):
            check_code('reset_password', target, wrong)
        OneTimeCode.objects.update(created_at=timezone.now() - timedelta(minutes=5))
        third, reason = issue_code('reset_password', target)
        self.assertEqual(reason, '')
        self.assertFalse(check_code('reset_password', target, third))   # even the right code is refused


class SignatureTest(TestCase):
    def test_non_ascii_header_is_refused_not_a_crash(self):
        self.assertFalse(valid_signature('secret', b'{}', 'é' * 128))


class InactiveInviteeTest(TestCase):
    def test_a_link_for_a_deactivated_user_does_not_work(self):
        from apps.accounts.models import User
        from apps.messaging.links import create_set_password_token, read_token
        user = User.objects.create_user(username='x@example.com', email='x@example.com', password='Long-enough-1', role='teacher')
        raw = create_set_password_token(user)
        self.assertIsNotNone(read_token(raw))
        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertIsNone(read_token(raw))
