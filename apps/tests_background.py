"""Background work: on a thread by default, on the database queue when a worker is running."""
import io
import pickle
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps import background
from apps.accounts.announce import announce_new_school
from apps.messaging import send

OUT_OF_TESTS = mock.patch.object(background.sys, 'argv', ['manage.py', 'runserver'])   # the runner makes everything immediate


def calls(log):
    def fn(*args):
        log.append(args)
    return fn


class ThreadModeTest(TestCase):

    def test_the_default_runs_on_a_thread(self):
        done = []
        with OUT_OF_TESTS, mock.patch('apps.background.threading.Thread') as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            background.after_response(calls(done), 'a', 1)
        self.assertEqual(done, [('a', 1)])


@override_settings(TASK_BACKEND='queue')
class QueueModeTest(TestCase):

    def test_the_work_is_handed_to_the_queue_not_run_now(self):
        done = []
        with OUT_OF_TESTS, mock.patch('django_q.tasks.async_task') as queued:
            background.after_response(calls(done), 'a', 1)
        queued.assert_called_once()
        self.assertEqual(done, [])

    def test_when_the_queue_cannot_take_it_the_work_still_runs(self):
        done = []
        with OUT_OF_TESTS, mock.patch('django_q.tasks.async_task', side_effect=RuntimeError('db down')), \
                mock.patch('apps.background.threading.Thread') as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            background.after_response(calls(done), 'a', 1)
        self.assertEqual(done, [('a', 1)])

    def test_the_signup_announcement_is_saved_for_the_worker_and_can_be_sent_from_it(self):
        from django_q.models import OrmQ
        from django_q.tasks import async_task
        cache.clear()
        send.OUTBOX.clear()
        res = APIClient().post('/api/auth/onboard/', {
            'email': 'owner@gmail.com', 'password': 'Zq7!trailing-Pass', 'first_name': 'Ada', 'last_name': 'Obi',
            'phone': '08000000000', 'school_name': 'Queue School', 'school_subdomain': 'queue-school',
            'school_type': 'secondary', 'school_students': 80}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        user_id = res.json()['user']['id']
        # What goes to the worker is plain values, so it can be saved and picked up later.
        pickle.loads(pickle.dumps((announce_new_school, user_id, '123456')))
        send.OUTBOX.clear()
        async_task(announce_new_school, user_id, '123456', sync=False)
        self.assertEqual(OrmQ.objects.count(), 1)
        self.assertEqual(send.OUTBOX, [])                         # nothing sent until a worker takes it
        task = OrmQ.objects.get().task
        announce_new_school(*task['args'])                        # what the worker does
        self.assertTrue(any(m['to'] == 'owner@gmail.com' for m in send.OUTBOX))


class QueueCheckTest(TestCase):

    def test_it_reports_the_setup_and_warns_when_work_waits_with_no_worker(self):
        from django_q.tasks import async_task
        async_task(announce_new_school, 'nobody', '', sync=False)
        from datetime import timedelta
        from django.utils import timezone
        out = io.StringIO()
        with override_settings(TASK_BACKEND='queue'):
            call_command('queue_check', stdout=out)
        text = out.getvalue()
        self.assertIn('TASK_BACKEND: queue', text)
        self.assertIn('Waiting in the queue: 1', text)
        self.assertNotIn('Is the worker running?', text)                 # it was only just queued
        out = io.StringIO()
        later = timezone.now() + timedelta(minutes=10)
        with override_settings(TASK_BACKEND='queue'), \
                mock.patch('apps.messaging.management.commands.queue_check.timezone.now', return_value=later):
            call_command('queue_check', stdout=out)
        self.assertIn('Is the worker running?', out.getvalue())

    def test_it_says_when_nothing_uses_a_worker(self):
        out = io.StringIO()
        call_command('queue_check', stdout=out)
        self.assertIn('no worker is used', out.getvalue())
