import json
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User


class PrivilegeEscalationTests(TestCase):
    def setUp(self):
        from apps.schools.models import School
        from rest_framework.test import APIClient
        self.school = School.objects.create(name='S', subdomain='s-esc')
        self.user = User.objects.create_user(
            username='stu', email='stu@example.com', password='x-Strong-pass-1',
            role='student', school=self.school,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_me_patch_cannot_change_role_or_school(self):
        resp = self.client.patch('/api/auth/me/', {'role': 'super_admin', 'first_name': 'New'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, 'student')
        self.assertEqual(self.user.first_name, 'New')

    def test_student_cannot_write_attendance_or_classes(self):
        self.assertEqual(self.client.post('/api/attendance/', {}, format='json').status_code, 403)
        self.assertEqual(self.client.post('/api/classes/', {}, format='json').status_code, 403)

    def test_student_cannot_read_audit_log(self):
        self.assertEqual(self.client.get('/api/audit/').status_code, 403)


MAIL = dict(RESEND_API_KEY='re_test',
            DEMO_FROM_EMAIL='Clarriva <onboarding@resend.dev>')


class GeneratedAdminEmailTests(TestCase):
    """A generated admin login reaches the new admin by email, and is still returned."""

    def setUp(self):
        self.owner = User.objects.create_user(
            username='owner', email='owner@example.com', password='owner-pass-1', role='super_admin',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner)

    def post(self, email='new@example.com'):
        return self.client.post('/api/auth/admin/generate-login/', {'email': email}, format='json')

    def test_the_new_admin_is_emailed_a_set_password_link(self):
        from apps.messaging import send as sending
        sending.OUTBOX.clear()
        res = self.post()
        self.assertEqual(res.status_code, 201)
        mail = sending.OUTBOX[-1]
        self.assertEqual(mail['to'], 'new@example.com')
        self.assertIn('/set-password?token=', mail['text'])
        self.assertNotIn('password', res.json())
        self.assertTrue(res.json()['emailed'])

    @override_settings(MESSAGING_BACKEND='resend', RESEND_API_KEY='')
    def test_the_login_still_works_when_email_is_not_set_up(self):
        res = self.post()
        self.assertEqual(res.status_code, 201)
        self.assertFalse(res.json()['emailed'])
        self.assertIn('/set-password?token=', res.json()['link'])

    def test_a_failed_email_does_not_lose_the_new_admin(self):
        with mock.patch('apps.messaging.send._deliver', side_effect=OSError('down')):
            res = self.post()
        self.assertEqual(res.status_code, 201)
        self.assertFalse(res.json()['emailed'])
        self.assertTrue(res.json()['link'])
        self.assertTrue(User.objects.filter(email='new@example.com').exists())
