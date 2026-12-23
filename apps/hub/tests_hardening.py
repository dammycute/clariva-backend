"""Review 20 Dec, the smaller fixes (written test-first).

1. The exam Wi-Fi screens leaked student names and the results file to anyone on the room network.
3. A hub could not be unpaired (no button, no route), on the laptop or in Clarriva.
4. A result Clarriva keeps refusing retried for ever with no way to say "somebody dealt with this".
(The unlock lockout, fix 2, is tested in tests_unlock.py.)
"""
import json
import uuid
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession

from . import agent
from .models import Hub, HubIdentity, HubPack, HubResultSent
from .outbox import attempt_record, outbox
from .results import DIFFERENT_COPY
from .tests import meta
from .tests_results import ResultsBase
from .tests_usbfile import UsbFileBase

LAPTOP = {'REMOTE_ADDR': '127.0.0.1'}
PHONE = {'REMOTE_ADDR': '192.168.0.77'}
NO_SLIP = 'This student is not on the list for this exam.'


@override_settings(HUB_MODE=True)
class WifiLeakTest(UsbFileBase):

    def refused_session(self):
        session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                             started_at=timezone.now(), submitted_at=timezone.now())
        ExamAnswer.objects.create(session=session, question=self.q, answer='Jupiter')
        HubResultSent.objects.create(session_id=session.pk, content_hash=attempt_record(session)['content_hash'],
                                     refused=NO_SLIP)
        agent.state()
        row = agent.state()
        row.last_summary = {'sent': 0, 'refused': [{'student': self.stu.get_full_name() or self.stu.username,
                                                    'exam': self.exam.title, 'reason': NO_SLIP}]}
        row.save()
        return session

    def test_the_results_file_is_made_only_on_the_laptop(self):
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())
        phone = APIClient().post('/api/hub/local/results-file/', **PHONE)
        self.assertEqual(phone.status_code, 403)
        self.assertNotIn('content', phone.data)
        self.assertEqual(APIClient().post('/api/hub/local/results-file/', **LAPTOP).status_code, 200)

    def test_a_forwarded_header_does_not_make_a_phone_the_laptop(self):
        res = APIClient().post('/api/hub/local/results-file/', HTTP_X_FORWARDED_FOR='127.0.0.1', **PHONE)
        self.assertEqual(res.status_code, 403)

    def test_a_phone_sees_counts_but_no_student_names_in_the_sync_status(self):
        self.refused_session()
        name = self.stu.get_full_name() or self.stu.username
        phone = APIClient().get('/api/hub/local/sync/', **PHONE)
        self.assertEqual(phone.status_code, 200)
        self.assertNotIn(name, json.dumps(phone.data, default=str))
        self.assertNotIn(self.exam.title, json.dumps(phone.data, default=str))
        self.assertEqual(phone.data['needs_attention_count'], 1)
        self.assertEqual(phone.data['needs_attention'], [])
        laptop = APIClient().get('/api/hub/local/sync/', **LAPTOP)
        self.assertIn(name, json.dumps(laptop.data, default=str))
        self.assertEqual(len(laptop.data['needs_attention']), 1)

    def test_a_sync_pressed_from_a_phone_does_not_return_names_either(self):
        self.refused_session()
        from unittest import mock
        from .outbox import ResultsReport
        report = ResultsReport(refused=[('Ada Obi', 'Science test', NO_SLIP)])
        with mock.patch('apps.hub.outbox.send_results', return_value=report), \
                mock.patch('apps.hub.client.cloud_time', return_value=timezone.now()), \
                mock.patch('apps.hub.chain.send_log', return_value=0), \
                mock.patch('apps.hub.sync.sync_packs', return_value=mock.Mock(downloaded=[], unchanged=[],
                                                                              kept_frozen=[], removed=[], problems=[])):
            res = APIClient().post('/api/hub/local/sync/', **PHONE)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertNotIn('Ada Obi', json.dumps(res.data, default=str))


@override_settings(HUB_MODE=True)
class HandledTest(UsbFileBase):

    def setUp(self):
        super().setUp()
        self.session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu,
                                                  status='submitted', started_at=timezone.now(),
                                                  submitted_at=timezone.now())
        ExamAnswer.objects.create(session=self.session, question=self.q, answer='Jupiter')
        self.record = attempt_record(self.session)

    def refuse(self, reason=NO_SLIP):
        HubResultSent.objects.update_or_create(session_id=self.session.pk, defaults={
            'content_hash': self.record['content_hash'], 'refused': reason, 'handled_at': None})

    def handle(self, **extra):
        return APIClient().post('/api/hub/local/results/handled/', {'session_id': str(self.session.pk)},
                                format='json', **{**LAPTOP, **extra})

    def test_a_refused_result_shows_as_needing_attention_with_the_reason(self):
        self.refuse()
        data = APIClient().get('/api/hub/local/sync/', **LAPTOP).data
        self.assertEqual([(r['student'], r['exam'], r['reason']) for r in data['needs_attention']],
                         [(self.stu.get_full_name() or self.stu.username, self.exam.title, NO_SLIP)])
        self.assertEqual(data['results_waiting'], 1)

    def test_marking_it_handled_stops_the_retries_and_clears_the_list(self):
        self.refuse()
        self.assertEqual(len(outbox()), 1)
        self.assertEqual(self.handle().status_code, 200)
        self.assertEqual(outbox(), [])
        data = APIClient().get('/api/hub/local/sync/', **LAPTOP).data
        self.assertEqual((data['needs_attention'], data['results_waiting']), ([], 0))
        self.assertIsNotNone(HubResultSent.objects.get().handled_at)

    def test_a_handled_result_that_changes_comes_back(self):
        self.refuse()
        self.handle()
        ExamAnswer.objects.filter(session=self.session).update(answer='Saturn')
        self.assertEqual(len(outbox()), 1)

    def test_only_the_laptop_can_mark_a_result_handled(self):
        self.refuse()
        self.assertEqual(self.handle(**PHONE).status_code, 403)
        self.assertIsNone(HubResultSent.objects.get().handled_at)

    def test_a_result_that_was_never_refused_cannot_be_marked(self):
        self.assertEqual(self.handle().status_code, 404)
        HubResultSent.objects.create(session_id=self.session.pk, content_hash=self.record['content_hash'])
        self.assertEqual(self.handle().status_code, 404)           # sent fine: nothing to handle

    def test_an_attempt_that_changed_since_it_was_refused_is_not_listed_until_it_is_tried_again(self):
        self.refuse()
        ExamAnswer.objects.filter(session=self.session).update(answer='Saturn')
        self.assertEqual(APIClient().get('/api/hub/local/sync/', **LAPTOP).data['needs_attention'], [])
        self.assertEqual(len(outbox()), 1)

    def test_a_settled_refusal_is_not_listed_as_needing_attention(self):
        self.refuse(DIFFERENT_COPY)
        self.assertEqual(APIClient().get('/api/hub/local/sync/', **LAPTOP).data['needs_attention'], [])
        self.assertEqual(self.handle().status_code, 404)

    def test_a_handled_result_is_still_in_the_usb_file(self):
        """Marking it handled only stops the retries; the attempt is never dropped from the file."""
        self.refuse()
        self.handle()
        from .usbfile import make_file
        self.assertEqual(make_file()[2], 1)


@override_settings(HUB_MODE=True)
class UnpairOnTheLaptopTest(ResultsBase):

    def setUp(self):
        super().setUp()
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')

    def unpair(self, body=None, **extra):
        return APIClient().post('/api/hub/local/unpair/', body or {}, format='json', **{**LAPTOP, **extra})

    def test_unpairing_forgets_the_school_so_the_laptop_can_pair_again(self):
        res = self.unpair()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(HubIdentity.objects.exists())
        self.assertFalse(APIClient().get('/api/hub/local/pair/', **LAPTOP).data['paired'])

    def test_only_the_laptop_can_unpair(self):
        self.assertEqual(self.unpair(**PHONE).status_code, 403)
        self.assertTrue(HubIdentity.objects.exists())

    def test_results_still_waiting_need_a_second_yes(self):
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())
        res = self.unpair()
        self.assertEqual((res.status_code, res.data['code']), (409, 'results_waiting'))
        self.assertTrue(HubIdentity.objects.exists())
        self.assertEqual(self.unpair({'anyway': True}).status_code, 200)
        self.assertFalse(HubIdentity.objects.exists())
        self.assertEqual(ExamSession.objects.count(), 1)                 # nothing is deleted from the laptop

    def test_unpairing_a_laptop_that_is_not_paired_is_plain(self):
        HubIdentity.objects.all().delete()
        self.assertEqual(self.unpair().status_code, 400)

    def test_the_old_schools_log_is_not_resent_to_whoever_the_laptop_pairs_with_next(self):
        from .models import HubSyncState
        agent.state()
        HubSyncState.objects.update(log_sent_seq=40)
        self.unpair()
        self.assertEqual(HubSyncState.objects.get().log_sent_seq, 40)

    def test_unpairing_is_logged(self):
        from .models import HubLogEntry
        self.unpair()
        self.assertTrue(HubLogEntry.objects.filter(kind='unpaired').exists())


@override_settings(HUB_MODE=True)
class FormerSchoolExamsTest(ResultsBase):
    """A laptop unpaired from one school and paired with another keeps the first school's opened exams (and their
    results) on disk, but shows and sends none of them."""

    def setUp(self):
        super().setUp()
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())

    def switch_school(self):
        HubIdentity.objects.update(school_id=uuid.uuid4(), school_name='Kings')

    def titles(self):
        return [e['title'] for e in APIClient().get('/api/hub/local/exams/', **LAPTOP).data['exams']]

    def test_the_former_schools_exams_are_not_listed_or_counted(self):
        self.assertEqual(self.titles(), [self.exam.title])
        self.switch_school()
        self.assertEqual(self.titles(), [])
        self.assertEqual(agent.status()['exams_on_hub'], 0)

    def test_the_former_schools_results_are_not_sent_to_the_new_school(self):
        self.assertEqual(len(outbox()), 1)
        self.switch_school()
        self.assertEqual(outbox(), [])

    def test_they_come_back_when_the_laptop_is_paired_with_that_school_again(self):
        self.switch_school()
        HubIdentity.objects.update(school_id=self.school.pk)
        self.assertEqual(self.titles(), [self.exam.title])
        self.assertEqual(ExamSession.objects.count(), 1)


class UnpairInClarrivaTest(ResultsBase):

    def unpair(self, user=None):
        return self.as_user(user or self.admin).post(f'/api/hub/hubs/{self.hub_id}/unpair/')

    def signed_call(self):
        path = '/api/hub/whoami/'
        from .signing import sign_headers
        return APIClient().get(path, **meta(sign_headers(self.hub_id, self.private, 'GET', path, b'')))

    def test_after_unpairing_the_old_laptops_signed_calls_are_refused(self):
        self.assertEqual(self.signed_call().status_code, 200)
        res = self.unpair()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.signed_call().status_code, 401)

    def test_the_hub_gets_a_new_pairing_code_shown_once_and_can_pair_again(self):
        res = self.unpair()
        self.assertEqual(res.data['status'], 'waiting')
        self.assertTrue(res.data['pairing_code'])
        again, _ = self.pair(res.data['pairing_code'])
        self.assertEqual(again.status_code, 200, again.data)
        self.assertEqual(Hub.objects.get(pk=self.hub_id).status, 'paired')

    def test_the_old_key_is_gone(self):
        self.unpair()
        self.assertEqual(Hub.objects.get(pk=self.hub_id).public_key, '')

    def test_a_hub_that_is_not_paired_or_is_switched_off_cannot_be_unpaired(self):
        self.as_user(self.admin).post(f'/api/hub/hubs/{self.hub_id}/revoke/')
        self.assertEqual(self.unpair().status_code, 400)
        waiting = self.make_hub('Second')
        self.assertEqual(self.as_user(self.admin).post(f'/api/hub/hubs/{waiting["id"]}/unpair/').status_code, 400)

    def test_only_a_school_admin_of_that_school_can_unpair(self):
        self.assertEqual(self.unpair(self.teacher).status_code, 403)
        self.assertEqual(Hub.objects.get(pk=self.hub_id).status, 'paired')
        self.assertEqual(self.signed_call().status_code, 200)

    def test_another_school_cannot_see_the_hub(self):
        self.assertEqual(self.unpair(self.other_admin).status_code, 404)
