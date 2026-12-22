"""Hub Lite Phase 2, milestone 2: Sync now and the automatic sync."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession

from . import agent
from .client import CloudError
from .models import HubIdentity, HubPack, HubSyncState
from .sync import SyncReport
from .tests_results import ResultsBase


@override_settings(HUB_MODE=True)
class SyncNowTest(ResultsBase):

    def setUp(self):
        super().setUp()
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())
        self.skew = 5
        self.online = True

        def fake_call(method, path, payload=None):
            if not self.online:
                raise CloudError('Could not reach Clarriva at http://cloud. Check the internet connection.')
            if path == '/api/hub/log/':
                return {'through': max(e['seq'] for e in payload['entries'])}
            return {'results': [{'session_id': r['session_id'], 'outcome': 'saved', 'reason': ''}
                                for r in payload['results']], 'clock_skew_seconds': self.skew}
        def fake_time():                                    # the clock check: Clarriva is `skew` seconds behind
            if not self.online:
                raise CloudError('Could not reach Clarriva at http://cloud. Check the internet connection.')
            return timezone.now() - timedelta(seconds=self.skew)
        for target, fake in (('apps.hub.outbox.call', fake_call), ('apps.hub.client.call', fake_call),
                             ('apps.hub.client.cloud_time', fake_time), ('apps.hub.sync.sync_packs', self.fake_packs)):
            patcher = mock.patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_packs(self):
        if not self.online:
            raise CloudError('Could not reach Clarriva.')
        return SyncReport(unchanged=[self.exam.title])

    def finished(self):
        session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                             started_at=timezone.now(), submitted_at=timezone.now())
        ExamAnswer.objects.create(session=session, question=self.q, answer='Jupiter')
        return session

    def test_status_shows_what_is_waiting_and_the_last_sync(self):
        self.finished()
        data = APIClient().get('/api/hub/local/sync/').data
        self.assertEqual((data['paired'], data['school'], data['results_waiting'], data['last_ok_at']),
                         (True, 'Queens', 1, None))

    def test_sync_now_sends_results_and_remembers_it(self):
        self.finished()
        res = APIClient().post('/api/hub/local/sync/')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data['summary']['sent'], res.data['results_waiting']), (1, 0))
        self.assertEqual(res.data['summary']['unchanged'], [self.exam.title])
        self.assertIsNotNone(res.data['last_ok_at'])
        self.assertFalse(res.data['clock_off'])

    def test_offline_keeps_results_and_says_why(self):
        self.finished()
        self.online = False
        res = APIClient().post('/api/hub/local/sync/')
        self.assertEqual(res.status_code, 502)
        self.assertEqual(list(res.data), ['detail'])           # only the message, so the screen shows it plainly
        self.assertIn('Could not reach Clarriva', res.data['detail'])
        status = APIClient().get('/api/hub/local/sync/').data
        self.assertEqual((status['results_waiting'], status['last_error'][:15]), (1, 'Could not reach'))
        self.online = True
        self.assertEqual(APIClient().post('/api/hub/local/sync/').data['results_waiting'], 0)
        self.assertEqual(HubSyncState.objects.get().last_error, '')

    def test_a_clock_far_off_is_shown(self):
        self.skew = -600
        self.finished()
        self.assertTrue(APIClient().post('/api/hub/local/sync/').data['clock_off'])

    def test_one_sync_at_a_time(self):
        self.assertTrue(agent._lock.acquire(blocking=False))
        try:
            self.assertEqual(APIClient().post('/api/hub/local/sync/').status_code, 409)
            with self.assertRaises(agent.SyncBusy):
                agent.sync_all()
        finally:
            agent._lock.release()

    def test_the_command_uses_the_same_sync(self):
        self.finished()
        out = StringIO()
        call_command('hub_sync', stdout=out)
        self.assertIn('Results sent: 1', out.getvalue())
        self.assertIn(f'Up to date: {self.exam.title}', out.getvalue())
        self.assertIsNotNone(HubSyncState.objects.get().last_ok_at)

    def test_every_sync_checks_the_clock_even_with_nothing_to_send(self):
        self.skew = 400
        APIClient().post('/api/hub/local/sync/')
        data = APIClient().get('/api/hub/local/sync/').data
        self.assertAlmostEqual(data['clock_skew_seconds'], 400, delta=3)
        self.assertTrue(data['clock_off'])
        self.assertIsNotNone(data['clock_checked_at'])

    def test_the_automatic_sync_starts_only_with_the_hub_server(self):
        self.addCleanup(agent._auto.update, on=False)
        self.assertFalse(APIClient().get('/api/hub/local/sync/').data['auto_on'])
        with mock.patch('apps.hub.agent.threading.Thread') as thread:
            with mock.patch('sys.argv', ['manage.py', 'test']):
                self.assertFalse(agent.start_auto_sync())
            with mock.patch('sys.argv', ['manage.py', 'runserver', '0.0.0.0:8000', '--noreload']):
                self.assertTrue(agent.start_auto_sync())
                with mock.patch.dict('os.environ', {'HUB_AUTOSYNC': '0'}):
                    self.assertFalse(agent.start_auto_sync())
            thread.assert_called_once()
            thread.return_value.start.assert_called_once()
        self.assertTrue(APIClient().get('/api/hub/local/sync/').data['auto_on'])

    def test_the_automatic_loop_survives_being_offline(self):
        self.online = False
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) > 2:
                raise KeyboardInterrupt          # stop the endless loop after two tries
        # The loop closes old database connections, which on Postgres would close the test's own.
        with mock.patch('apps.hub.agent.time.sleep', side_effect=fake_sleep), \
                mock.patch('apps.hub.agent.close_old_connections'):
            with self.assertRaises(KeyboardInterrupt):
                agent._loop()
        self.assertEqual(sleeps, [agent.AUTO_EVERY_SECONDS] * 3)
        self.assertIn('Could not reach', HubSyncState.objects.get().last_error)


class SyncScreenOffTheHubTest(ResultsBase):

    def test_not_in_the_cloud(self):
        self.assertEqual(APIClient().get('/api/hub/local/sync/').status_code, 404)
        self.assertFalse(agent.start_auto_sync())

