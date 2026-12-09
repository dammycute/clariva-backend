"""Web push: a person turns alerts on for a device, and notices and announcements reach it."""
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.comms.models import Announcement, Notification, PushSubscription
from apps.schools.models import School

BASE = '/api/portal/push/'
KEYS = {'VAPID_PUBLIC_KEY': 'pub', 'VAPID_PRIVATE_KEY': 'priv'}
OFF = {'VAPID_PUBLIC_KEY': '', 'VAPID_PRIVATE_KEY': ''}


def person(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


def sub_body(endpoint='https://push.example/abc'):
    return {'endpoint': endpoint, 'p256dh': 'p', 'auth': 'a'}


class PushTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='Push School', subdomain='push-a')
        self.admin = person('admin@p.test', 'school_admin', self.school)
        self.teacher = person('teacher@p.test', 'teacher', self.school)
        self.student = person('stu@p.test', 'student', self.school)
        self.api = APIClient()

    @override_settings(**KEYS)
    def test_a_person_can_subscribe_and_unsubscribe(self):
        self.api.force_authenticate(self.student)
        self.assertEqual(self.api.post(BASE + 'subscribe/', sub_body(), format='json').status_code, 204)
        self.assertEqual(PushSubscription.objects.filter(user=self.student).count(), 1)
        self.api.post(BASE + 'unsubscribe/', {'endpoint': 'https://push.example/abc'}, format='json')
        self.assertEqual(PushSubscription.objects.count(), 0)

    @override_settings(**KEYS)
    def test_a_person_cannot_remove_someone_elses_device(self):
        PushSubscription.objects.create(user=self.teacher, endpoint='https://push.example/t', p256dh='p', auth='a')
        self.api.force_authenticate(self.student)
        self.api.post(BASE + 'unsubscribe/', {'endpoint': 'https://push.example/t'}, format='json')
        self.assertEqual(PushSubscription.objects.count(), 1)

    @override_settings(**KEYS)
    def test_the_same_device_moves_to_whoever_signs_in(self):
        self.api.force_authenticate(self.student)
        self.api.post(BASE + 'subscribe/', sub_body(), format='json')
        self.api.force_authenticate(self.teacher)
        self.api.post(BASE + 'subscribe/', sub_body(), format='json')
        self.assertEqual(PushSubscription.objects.get().user, self.teacher)

    def test_it_needs_a_sign_in_and_a_valid_body(self):
        self.assertEqual(self.api.get(BASE + 'key/').status_code, 401)
        with override_settings(**KEYS):
            self.api.force_authenticate(self.student)
            self.assertEqual(self.api.post(BASE + 'subscribe/', {'endpoint': 'not a url'}, format='json').status_code, 400)

    @override_settings(**OFF)
    def test_key_is_empty_and_subscribing_refused_when_push_is_off(self):
        self.api.force_authenticate(self.student)
        self.assertEqual(self.api.get(BASE + 'key/').json(), {'enabled': False, 'key': ''})
        self.assertEqual(self.api.post(BASE + 'subscribe/', sub_body(), format='json').status_code, 503)

    @override_settings(**KEYS)
    def test_the_public_key_is_given_when_on(self):
        self.api.force_authenticate(self.student)
        self.assertEqual(self.api.get(BASE + 'key/').json(), {'enabled': True, 'key': 'pub'})

    @override_settings(**KEYS)
    def test_a_new_notice_is_pushed_to_its_owner_only(self):
        PushSubscription.objects.create(user=self.student, endpoint='https://push.example/s', p256dh='p', auth='a')
        PushSubscription.objects.create(user=self.teacher, endpoint='https://push.example/t', p256dh='p', auth='a')
        with mock.patch('pywebpush.webpush') as send:
            Notification.objects.create(school=self.school, recipient=self.student, notif_type='fee', title='Fee',
                                        message='Invoice', link='/student')
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.kwargs['subscription_info']['endpoint'], 'https://push.example/s')

    @override_settings(**OFF)
    def test_nothing_is_sent_when_push_is_off(self):
        PushSubscription.objects.create(user=self.student, endpoint='https://push.example/s', p256dh='p', auth='a')
        with mock.patch('pywebpush.webpush') as send:
            Notification.objects.create(school=self.school, recipient=self.student, notif_type='fee', title='Fee', message='x')
        send.assert_not_called()

    @override_settings(**KEYS)
    def test_a_gone_device_is_forgotten(self):
        from pywebpush import WebPushException
        PushSubscription.objects.create(user=self.student, endpoint='https://push.example/s', p256dh='p', auth='a')
        gone = mock.Mock(status_code=410)
        with mock.patch('pywebpush.webpush', side_effect=WebPushException('gone', response=gone)):
            Notification.objects.create(school=self.school, recipient=self.student, notif_type='fee', title='Fee', message='x')
        self.assertEqual(PushSubscription.objects.count(), 0)

    @override_settings(**KEYS)
    def test_a_failing_send_never_breaks_the_request(self):
        PushSubscription.objects.create(user=self.student, endpoint='https://push.example/s', p256dh='p', auth='a')
        with mock.patch('pywebpush.webpush', side_effect=RuntimeError('boom')):
            Notification.objects.create(school=self.school, recipient=self.student, notif_type='fee', title='Fee', message='x')
        self.assertEqual(PushSubscription.objects.count(), 1)

    @override_settings(**KEYS)
    def test_a_published_announcement_reaches_only_its_audience_in_its_school(self):
        other = School.objects.create(name='Other', subdomain='push-b')
        for who in (self.student, self.teacher, person('o@p.test', 'student', other)):
            PushSubscription.objects.create(user=who, endpoint=f'https://push.example/{who.email}', p256dh='p', auth='a')
        self.api.force_authenticate(self.admin)
        with mock.patch('pywebpush.webpush') as send:
            made = self.api.post('/api/comms/', {'title': 'Hello', 'body': 'Teachers meet', 'audience': 'Teachers Only',
                                                 'published_at': timezone.now().isoformat()}, format='json')
        self.assertEqual(made.status_code, 201, made.content)
        sent = [c.kwargs['subscription_info']['endpoint'] for c in send.call_args_list]
        self.assertEqual(sent, ['https://push.example/teacher@p.test'])
        self.assertTrue(Announcement.objects.filter(title='Hello').exists())
