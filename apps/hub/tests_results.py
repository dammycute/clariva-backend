"""Hub Lite Phase 2, milestone 1: attempts sat on the hub reach Clarriva and are marked there."""
import json
import uuid
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession, Question

from .models import Hub, HubPack, HubResult, HubResultSent
from .outbox import content_hash, outbox, send_results
from .signing import sign_headers
from .tests import meta
from .tests_packs import SECRET_ANSWER, PackBase


class ResultsBase(PackBase):
    def setUp(self):
        super().setUp()
        self.as_user(self.admin).post(f'/api/hub/exams/{self.exam.id}/slips/', {}, format='json')

    def hub_post(self, body):
        raw = json.dumps(body).encode()
        path = '/api/hub/results/'
        return APIClient().post(path, raw, content_type='application/json',
                                **meta(sign_headers(self.hub_id, self.private, 'POST', path, raw)))

    def record(self, answers=None, **extra):
        now = timezone.now()
        rec = {'session_id': str(uuid.uuid4()), 'exam_id': str(self.exam.id), 'student_id': str(self.stu.pk),
               'pack_version': 1, 'started_at': (now - timedelta(minutes=20)).isoformat(),
               'submitted_at': (now - timedelta(minutes=2)).isoformat(),
               'deadline': (now + timedelta(minutes=10)).isoformat(),
               'answers': {str(self.q.id): SECRET_ANSWER} if answers is None else answers,
               'question_order': [str(self.q.id)], 'tab_switches': 1, 'late_submission': False,
               'auto_submitted': False, **extra}
        rec['content_hash'] = content_hash(rec)
        return rec

    def send(self, *records, hub_time=None):
        res = self.hub_post({'hub_time': (hub_time or timezone.now()).isoformat(), 'results': list(records)})
        self.assertEqual(res.status_code, 200, res.content)
        return [(r['outcome'], r['reason']) for r in res.data['results']]


class ReceiveTest(ResultsBase):

    def test_an_attempt_is_marked_and_kept_like_an_online_one(self):
        rec = self.record(late_submission=True)
        self.assertEqual(self.send(rec, hub_time=timezone.now() + timedelta(minutes=3)), [('saved', '')])
        session = ExamSession.objects.get(pk=rec['session_id'])
        self.assertEqual((session.score, session.total_marks, session.passed, session.status), (2, 2, True, 'submitted'))
        self.assertEqual(session.answers, {str(self.q.id): SECRET_ANSWER})
        self.assertTrue(session.late_submission)
        self.assertEqual(session.tab_switches, 1)
        self.assertEqual(ExamAnswer.objects.get(session=session).answer, SECRET_ANSWER)
        self.assertEqual(HubResult.objects.get().via, 'sync')
        hub = Hub.objects.get(pk=self.hub_id)
        self.assertAlmostEqual(hub.clock_skew_seconds, 180, delta=5)
        self.assertIsNotNone(hub.last_results_at)

    def test_a_wrong_answer_scores_nothing(self):
        rec = self.record({str(self.q.id): 'Mars'})
        self.send(rec)
        self.assertEqual(ExamSession.objects.get(pk=rec['session_id']).score, 0)

    def test_sending_the_same_attempt_again_counts_once(self):
        rec = self.record()
        self.assertEqual(self.send(rec, rec), [('saved', ''), ('already_there', '')])
        self.assertEqual(self.send(rec), [('already_there', '')])
        self.assertEqual(ExamSession.objects.count(), 1)

    def test_a_different_copy_later_is_refused_and_noted(self):
        rec = self.record()
        self.send(rec)
        changed = {**rec, 'answers': {str(self.q.id): 'Mars'}}
        changed['content_hash'] = content_hash(changed)
        outcome, reason = self.send(changed)[0]
        self.assertEqual(outcome, 'refused')
        self.assertIn('first one is kept', reason)
        self.assertEqual(ExamSession.objects.get(pk=rec['session_id']).score, 2)
        self.assertIn('different copy', HubResult.objects.get().problem)

    def test_a_damaged_attempt_is_refused(self):
        rec = self.record()
        rec['answers'] = {str(self.q.id): 'Mars'}
        self.assertEqual(self.send(rec)[0][0], 'refused')
        self.assertFalse(ExamSession.objects.exists())

    def test_only_this_schools_exams_and_students_with_slips(self):
        from apps.exams.models import Exam
        other_exam = Exam.objects.create(school=self.other, title='Kings test', duration_mins=10, status='published')
        self.assertEqual(self.send(self.record(exam_id=str(other_exam.id)))[0][0], 'refused')
        self.assertEqual(self.send(self.record(student_id=str(self.not_in_class.pk)))[0][0], 'refused')
        self.assertFalse(ExamSession.objects.exists())

    def test_answers_to_unknown_questions_are_dropped(self):
        other_q = Question.objects.create(school=self.school, body='Elsewhere', question_type='short_answer',
                                          correct_answer='x', mark=5)
        rec = self.record({str(self.q.id): SECRET_ANSWER, str(other_q.id): 'x', 'nonsense': 'y'})
        self.send(rec)
        session = ExamSession.objects.get(pk=rec['session_id'])
        self.assertEqual(list(session.answers), [str(self.q.id)])
        self.assertEqual((session.score, session.total_marks), (2, 2))

    def test_an_attempt_already_in_clarriva_is_kept(self):
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted', score=1)
        outcome, reason = self.send(self.record())[0]
        self.assertEqual(outcome, 'refused')
        self.assertIn('already has an attempt', reason)
        self.assertEqual(ExamSession.objects.get().score, 1)
        self.assertIn('already had an attempt', HubResult.objects.get().problem)

    def test_report_card_part_waits_while_results_are_held(self):
        self.exam.release_mode = 'manual'
        self.exam.save()
        with mock.patch('apps.exams.cbt.post_grade') as post:
            self.send(self.record())
        post.assert_not_called()

    def test_report_card_part_is_written_when_results_show(self):
        self.exam.release_mode = 'immediate'
        self.exam.save()
        with mock.patch('apps.exams.cbt.post_grade') as post:
            self.send(self.record())
        post.assert_called_once()

    def test_a_hub_attempt_cannot_be_removed_for_a_retake(self):
        rec = self.record()
        self.send(rec)
        staff = self.as_user(self.admin)
        listed = staff.get(f'/api/exams/sessions/?exam={self.exam.id}').data
        rows = listed['results'] if isinstance(listed, dict) else listed
        self.assertEqual([r['from_hub'] for r in rows], [True])
        self.assertEqual(staff.post(f'/api/exams/sessions/{rec["session_id"]}/reset/').status_code, 409)
        self.assertEqual(staff.delete(f'/api/exams/sessions/{rec["session_id"]}/').status_code, 400)
        self.assertTrue(ExamSession.objects.filter(pk=rec['session_id']).exists())

    def test_an_online_attempt_can_still_be_removed_for_a_retake(self):
        online = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted')
        res = self.as_user(self.admin).post(f'/api/exams/sessions/{online.pk}/reset/')
        self.assertEqual(res.status_code, 200, res.content)

    def test_only_a_paired_hub_may_send_and_not_too_much_at_once(self):
        res = APIClient().post('/api/hub/results/', {'results': []}, format='json')
        self.assertIn(res.status_code, (401, 403))
        res = self.hub_post({'results': [self.record() for _ in range(201)]})
        self.assertEqual(res.status_code, 400)
        Hub.objects.filter(pk=self.hub_id).update(revoked_at=timezone.now(), )
        self.assertIn(self.hub_post({'results': []}).status_code, (401, 403))


@override_settings(HUB_MODE=True)
class OutboxTest(ResultsBase):
    """The hub side, with the cloud replaced by a stand-in that answers like ReceiveTest's cloud."""

    def setUp(self):
        super().setUp()
        HubPack.objects.create(exam_id=self.exam.id, version=3, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())
        self.sent = []
        self.reply = lambda rec: {'session_id': rec['session_id'], 'outcome': 'saved', 'reason': ''}

        def fake_call(method, path, payload=None):
            self.assertEqual((method, path), ('POST', '/api/hub/results/'))
            self.sent.append(payload)
            return {'results': [self.reply(r) for r in payload['results']], 'clock_skew_seconds': 4}
        patcher = mock.patch('apps.hub.outbox.call', side_effect=fake_call)
        patcher.start()
        self.addCleanup(patcher.stop)

    def attempt(self, student, status='submitted', deadline=None):
        session = ExamSession.objects.create(
            school=self.school, exam=self.exam, student=student, status=status, started_at=timezone.now(),
            submitted_at=timezone.now() if status == 'submitted' else None,
            deadline=deadline or timezone.now() + timedelta(minutes=20))
        ExamAnswer.objects.create(session=session, question=self.q, answer='Jupiter')
        return session

    def test_submitted_attempts_go_once_without_any_score(self):
        session = self.attempt(self.stu)
        report = send_results()
        self.assertEqual((report.sent, report.clock_skew_seconds), (1, 4))
        rec = self.sent[0]['results'][0]
        self.assertEqual((rec['session_id'], rec['pack_version']), (str(session.pk), 3))
        self.assertEqual(rec['answers'], {str(self.q.id): 'Jupiter'})
        self.assertNotIn('score', json.dumps(self.sent))
        self.assertEqual(rec['content_hash'], content_hash(rec))
        self.assertTrue(HubResultSent.objects.filter(session_id=session.pk).exists())
        self.assertEqual(send_results().sent, 0)
        self.assertEqual(len(self.sent), 1)

    def test_attempts_still_running_wait(self):
        self.attempt(self.stu, status='active')
        report = send_results()
        self.assertEqual((report.sent, report.waiting), (0, 1))
        self.assertEqual(self.sent, [])

    def test_attempts_whose_time_is_up_are_closed_and_sent(self):
        session = self.attempt(self.stu, status='active', deadline=timezone.now() - timedelta(hours=1))
        self.assertEqual(send_results().sent, 1)
        session.refresh_from_db()
        self.assertEqual((session.status, session.auto_submitted, session.score), ('submitted', True, None))

    def test_a_refused_attempt_is_reported_and_stays_waiting_to_be_sent_again(self):
        self.attempt(self.stu)
        self.reply = lambda rec: {'session_id': rec['session_id'], 'outcome': 'refused', 'reason': 'No slip.'}
        report = send_results()
        self.assertEqual([r[2] for r in report.refused], ['No slip.'])
        self.assertEqual(HubResultSent.objects.get().refused, 'No slip.')       # kept to show it, but not settled
        self.assertEqual(len(outbox()), 1)                          # still waiting; the next sync tries again

    def test_a_refusal_that_can_never_change_is_settled(self):
        from .results import DIFFERENT_COPY
        self.attempt(self.stu)
        self.reply = lambda rec: {'session_id': rec['session_id'], 'outcome': 'refused', 'reason': DIFFERENT_COPY}
        send_results()
        self.assertEqual(HubResultSent.objects.get().refused, DIFFERENT_COPY)
        self.assertEqual(outbox(), [])

    def test_nothing_is_lost_when_the_connection_drops(self):
        from .client import CloudError
        self.attempt(self.stu)
        with mock.patch('apps.hub.outbox.call', side_effect=CloudError('Could not reach Clarriva.')):
            with self.assertRaises(CloudError):
                send_results()
        self.assertEqual(len(outbox()), 1)
        self.assertEqual(send_results().sent, 1)
