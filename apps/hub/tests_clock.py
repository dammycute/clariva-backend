"""Review 20 Dec, bugs 1 and 2, tested on the real paths (nothing here fakes the measured clock difference).

1. A laptop whose clock is far off could never be told so: Clarriva refuses every signed call more than five minutes off,
   and the clock check was itself a signed call. The hub now asks an open time endpoint instead.
2. A refused result was saved as "sent", so it was never sent again and left "results waiting". Only a refusal that
   can never change (the first copy is kept) is settled; every other refusal stays waiting and is tried again.
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession
from apps.students.models import StudentProfile

from . import agent
from .client import CloudError, cloud_time
from .models import HubIdentity, HubPack, HubResult, HubResultSent
from .outbox import outbox, send_results
from .results import FINAL_REFUSALS
from .tests import meta

from .tests_results import ResultsBase

CLOUD = 'http://cloud'


class _Reply:
    """The part of a `requests` reply the hub reads, made from the cloud's own reply."""

    def __init__(self, response):
        self.status_code, self.text, self.headers = response.status_code, response.content.decode(), {}
        self._response = response

    def json(self):
        return self._response.json()


@override_settings(HUB_MODE=True)
class RealWireBase(ResultsBase):
    """The hub talks to the real cloud views: real signing, real five-minute check, only the network is replaced."""

    def setUp(self):
        super().setUp()
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url=CLOUD, private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        self.laptop_offset = 0          # seconds the laptop's clock is ahead of Clarriva's
        for target, fake in (('apps.hub.client.requests.request', self._request),
                             ('apps.hub.client.requests.get', self._get)):
            patcher = mock.patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _request(self, method, url, data=None, headers=None, timeout=None):
        extra = meta(headers or {})
        return _Reply(APIClient().generic(method, url.replace(CLOUD, ''), data or b'',
                                          content_type=(headers or {}).get('Content-Type', 'application/json'), **extra))

    def _get(self, url, timeout=None, **kwargs):
        return _Reply(APIClient().get(url.replace(CLOUD, '')))

    def laptop_clock(self, seconds_ahead):
        """Move only the laptop's clock (what the hub signs with, and what it compares with Clarriva's)."""
        real_time = __import__('time').time
        offset = timedelta(seconds=seconds_ahead)
        for target, value in (('apps.hub.signing.time', SimpleNamespace(time=lambda: real_time() + seconds_ahead)),
                              ('apps.hub.agent.timezone', SimpleNamespace(now=lambda: timezone.now() + offset))):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class ClockCheckTest(RealWireBase):

    def test_the_time_endpoint_is_open_and_says_what_time_it_is(self):
        res = APIClient().get('/api/hub/time/')
        self.assertEqual(res.status_code, 200)
        from django.utils.dateparse import parse_datetime
        self.assertLess(abs((parse_datetime(res.data['server_time']) - timezone.now()).total_seconds()), 5)

    def test_the_time_endpoint_is_throttled(self):
        statuses = {APIClient().get('/api/hub/time/').status_code for _ in range(70)}
        self.assertIn(429, statuses)

    def test_a_laptop_ten_minutes_ahead_is_measured_although_clarriva_refuses_its_signed_calls(self):
        self.laptop_clock(+600)
        with self.assertRaises(CloudError) as caught:
            agent.sync_all()
        self.assertIn('clock', str(caught.exception).lower())          # the signed calls really were refused
        self.assertAlmostEqual(agent.state().clock_skew_seconds, 600, delta=5)
        self.assertTrue(agent.status()['clock_off'])
        skew, text = agent.clock_problem()
        self.assertAlmostEqual(skew, 600, delta=5)
        self.assertIn('ahead of', text)

    def test_a_laptop_ten_minutes_behind_is_measured_too(self):
        self.laptop_clock(-600)
        self.assertAlmostEqual(agent.check_clock(), -600, delta=5)
        self.assertIn('behind', agent.clock_problem()[1])

    def test_a_laptop_a_few_minutes_off_warns_but_does_not_block(self):
        self.laptop_clock(+200)
        self.assertAlmostEqual(agent.check_clock(), 200, delta=5)
        self.assertTrue(agent.status()['clock_off'])
        self.assertIsNone(agent.clock_problem())

    def test_a_right_clock_is_fine(self):
        self.assertAlmostEqual(agent.check_clock(), 0, delta=3)
        self.assertIsNone(agent.clock_problem())

    def test_an_older_cloud_without_the_time_endpoint_still_gives_the_time_in_its_date_header(self):
        older = SimpleNamespace(status_code=404, text='', headers={'Date': 'Sun, 20 Dec 2026 15:00:00 GMT'},
                                json=lambda: {})
        with mock.patch('apps.hub.client.requests.get', return_value=older):
            self.assertEqual(cloud_time().isoformat(), '2026-12-20T15:00:00+00:00')

    def test_no_internet_is_a_cloud_error_not_a_crash(self):
        import requests
        with mock.patch('apps.hub.client.requests.get', side_effect=requests.ConnectionError()):
            with self.assertRaises(CloudError):
                cloud_time()


class RefusedResultsTest(RealWireBase):

    def finished(self):
        session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                             started_at=timezone.now() - timedelta(minutes=20),
                                             submitted_at=timezone.now() - timedelta(minutes=2))
        ExamAnswer.objects.create(session=session, question=self.q, answer='Jupiter')
        return session

    def setUp(self):
        super().setUp()
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())

    def test_a_result_the_cloud_refused_for_now_is_still_waiting_and_is_sent_again(self):
        from apps.hub.models import TermPin
        session = self.finished()
        pins = TermPin.objects.filter(student=self.stu)
        saved = list(pins.values())
        pins.delete()                                   # Clarriva has no slip for this student, and they are
        StudentProfile.objects.filter(user=self.stu).update(class_group=self.cls_b)     # not in the exam's class
        report = send_results()
        self.assertEqual(len(report.refused), 1)
        self.assertEqual([r['session_id'] for r in outbox()], [str(session.pk)])      # still waiting
        self.assertEqual(HubResultSent.objects.get(session_id=session.pk).refused, 'This student is not on the list for this exam.')
        self.assertIsNone(HubResultSent.objects.get(session_id=session.pk).handled_at)      # kept to show it, not settled
        StudentProfile.objects.filter(user=self.stu).update(class_group=self.cls)
        for row in saved:                               # the school fixes it on Clarriva (class corrected)
            TermPin.objects.create(**{k: v for k, v in row.items() if k != 'id'})
        again = send_results()                          # (the test hub and cloud share one database, so Clarriva
        self.assertEqual(again.refused, [])             # may answer "already there" instead of "saved")
        self.assertEqual(again.sent + again.already_there, 1)
        self.assertTrue(HubResultSent.objects.filter(session_id=session.pk, refused='').exists())
        self.assertEqual(outbox(), [])

    def test_a_result_that_was_wrongly_settled_before_this_fix_is_sent_again(self):
        session = self.finished()
        from .outbox import attempt_record
        record = attempt_record(session)
        HubResultSent.objects.create(session_id=session.pk, content_hash=record['content_hash'],
                                     refused='This student is not on the list for this exam.')
        self.assertEqual(len(outbox()), 1)

    def test_a_refusal_that_can_never_change_is_settled_and_not_left_waiting(self):
        from .models import Hub
        session = self.finished()
        HubResult.objects.create(session_id=session.pk, hub=Hub.objects.get(pk=self.hub_id), school_id=self.school.pk,
                                 exam=self.exam, student_id=self.stu.pk, content_hash='an-older-copy', via='sync')
        self.assertEqual(len(outbox()), 1)
        report = send_results()                         # Clarriva already holds a different copy and keeps it
        self.assertEqual(len(report.refused), 1)
        self.assertIn(report.refused[0][2], FINAL_REFUSALS)
        self.assertEqual(outbox(), [])                  # nothing can change this, so it is not "waiting" forever
        self.assertTrue(HubResultSent.objects.filter(session_id=session.pk, refused=report.refused[0][2]).exists())

    def test_the_damaged_message_is_true(self):
        """'It will be sent again' was in the refusal text; prove it for a record damaged on the way."""
        from .results import receive_one
        session = self.finished()
        from .outbox import attempt_record
        record = attempt_record(session)
        record['tab_switches'] = 99                     # changed after the hash was made
        outcome, reason = receive_one(self.school.pk, None, record)
        self.assertEqual((outcome, 'sent again' in reason), ('refused', True))
        self.assertNotIn(reason, FINAL_REFUSALS)
        self.assertEqual(len(outbox()), 1)              # the hub's own record is fine, so it is sent again
