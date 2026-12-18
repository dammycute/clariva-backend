"""Hub Lite Phase 2, milestone 4: the hub's tamper record, and warnings about hub exams."""
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession, Question

from .agent import state, sync_all
from .chain import START, entries, entry_hash, receive_log, record
from .local import pin_sign_in
from .models import Hub, HubIdentity, HubLogEntry, HubLogReceived, HubPack
from .signing import sign_headers
from .tests import meta
from .tests_results import ResultsBase
from .tests_usbfile import UsbFileBase


def hub_log(n=3, note=''):
    """A hub writing n entries; returns them as they would be sent."""
    with override_settings(HUB_MODE=True):
        for i in range(n):
            record('device_freed', exam_id=None, student_id=None, note=f'{note}{i}')
    return entries()


class RecordOnTheHubTest(ResultsBase):

    def test_each_entry_holds_the_fingerprint_of_the_one_before(self):
        log = hub_log(3)
        self.assertEqual([e['seq'] for e in log], [1, 2, 3])
        self.assertEqual(log[0]['prev_hash'], START)
        self.assertEqual(log[1]['prev_hash'], log[0]['hash'])
        self.assertTrue(all(entry_hash(e) == e['hash'] for e in log))

    def test_nothing_is_recorded_off_the_hub(self):
        self.assertIsNone(record('signed_in'))
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())
        self.assertFalse(HubLogEntry.objects.exists())

    def test_starts_and_submissions_are_recorded_once(self):
        with override_settings(HUB_MODE=True):
            s = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='active',
                                           started_at=timezone.now())
            s.tab_switches = 1
            s.save()
            s.status, s.submitted_at, s.auto_submitted = 'submitted', timezone.now(), True
            s.save()
            s.save()
        kinds = list(HubLogEntry.objects.values_list('kind', 'session_id', 'detail'))
        self.assertEqual([k for k, _, _ in kinds], ['started', 'submitted'])
        self.assertEqual(kinds[1][1], s.pk)
        self.assertEqual(kinds[1][2], {'auto': True, 'late': False})

    def test_a_pin_sign_in_is_recorded(self):
        pin = self.as_user(self.admin).post(f'/api/hub/exams/{self.exam.id}/slips/', {'replace': True},
                                            format='json').data['slips'][0]['pin']
        from .local import import_roster
        from .packs import build_manifest
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, end_time=self.exam.end_time, nonce='n', ciphertext='c')
        with override_settings(HUB_MODE=True):
            import_roster(build_manifest(self.exam))
            self.assertIsNotNone(pin_sign_in('Q001', pin))
        entry = HubLogEntry.objects.get()
        self.assertEqual((entry.kind, entry.exam_id, entry.student_id), ('signed_in', self.exam.id, self.stu.pk))


class ReceiveLogTest(ResultsBase):

    def setUp(self):
        super().setUp()
        self.hub = Hub.objects.get(pk=self.hub_id)

    def post_log(self, items):
        raw = json.dumps({'entries': items}).encode()
        path = '/api/hub/log/'
        return APIClient().post(path, raw, content_type='application/json',
                                **meta(sign_headers(self.hub_id, self.private, 'POST', path, raw)))

    def test_a_whole_log_joins_and_sending_again_changes_nothing(self):
        log = hub_log(3)
        res = self.post_log(log)
        self.assertEqual((res.status_code, res.data['through']), (200, 3))
        self.post_log(log)
        self.assertEqual(HubLogReceived.objects.count(), 3)
        self.assertTrue(all(HubLogReceived.objects.values_list('joins', flat=True)))

    def test_a_changed_entry_is_kept_and_marked(self):
        log = hub_log(3)
        log[1]['detail'] = {'note': 'something else'}
        receive_log(self.hub, log)
        self.assertEqual(dict(HubLogReceived.objects.values_list('seq', 'problem')), {1: '', 2: 'changed', 3: ''})

    def test_a_log_written_again_from_the_start_does_not_join(self):
        receive_log(self.hub, hub_log(2))
        HubLogEntry.objects.all().delete()
        fresh = hub_log(3, note='new')         # a new log: entries 1 and 2 differ from what Clarriva had
        receive_log(self.hub, fresh)
        self.assertEqual(list(HubLogReceived.objects.filter(joins=False).values_list('seq', 'problem')),
                         [(1, 'rewritten'), (2, 'rewritten')])        # the warning shows; 3 follows the new log

    def test_a_missing_part_is_marked(self):
        log = hub_log(3)
        receive_log(self.hub, [log[0], log[2]])
        self.assertEqual(HubLogReceived.objects.get(seq=3).problem, 'gap')

    def test_rubbish_is_left_out(self):
        log = hub_log(1)
        self.assertEqual(receive_log(self.hub, ['x', {'seq': 'a'}, {**log[0], 'kind': 'made_up'}]), 0)
        self.assertFalse(HubLogReceived.objects.exists())
        self.assertEqual(self.post_log('x').status_code, 400)

    def test_only_a_paired_hub_may_send(self):
        res = APIClient().post('/api/hub/log/', {'entries': []}, format='json')
        self.assertIn(res.status_code, (401, 403))


class SendLogTest(ResultsBase):

    def test_sync_sends_the_log_and_remembers_how_far(self):
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        hub = Hub.objects.get(pk=self.hub_id)
        sent = []

        def fake_call(method, path, payload=None):
            if path == '/api/hub/log/':
                sent.append([e['seq'] for e in payload['entries']])
                return {'through': receive_log(hub, payload['entries'])}
            if path == '/api/hub/whoami/':
                return {'server_time': timezone.now().isoformat()}
            return {'results': [], 'results_key': 'k'}
        hub_log(2)
        with mock.patch('apps.hub.client.call', side_effect=fake_call), \
                mock.patch('apps.hub.outbox.call', side_effect=fake_call), \
                mock.patch('apps.hub.sync.sync_packs', return_value=mock.Mock(
                    downloaded=[], unchanged=[], kept_frozen=[], removed=[], problems=[])):
            self.assertEqual(sync_all()['log_sent'], 2)
            hub_log(1)
            sync_all()
        self.assertEqual(sent, [[1, 2], [3]])
        self.assertEqual(state().log_sent_seq, 3)
        self.assertEqual(HubLogReceived.objects.filter(joins=True).count(), 3)


class LogInFileTest(UsbFileBase):

    def test_the_usb_file_carries_the_log(self):
        hub_log(2)
        _, text, _, _ = self.hub_file()
        HubLogEntry.objects.all().delete()
        self.assertEqual(self.upload(text).status_code, 200)
        self.assertEqual(list(HubLogReceived.objects.values_list('seq', 'via', 'joins')),
                         [(1, 'file', True), (2, 'file', True)])


class FlagsTest(ResultsBase):

    def setUp(self):
        super().setUp()
        self.hub = Hub.objects.get(pk=self.hub_id)
        self.other = self._student('stu4', self.cls, 'Q004')
        self.as_user(self.admin).post(f'/api/hub/exams/{self.exam.id}/slips/', {}, format='json')
        self.q2 = Question.objects.create(school=self.school, exam=self.exam, body='2+2?', question_type='mcq',
                                          options=['3', '4', '5', '6'], correct_answer='B', mark=1)
        self.q3 = Question.objects.create(school=self.school, exam=self.exam, body='3+3?', question_type='mcq',
                                          options=['5', '6', '7', '8'], correct_answer='B', mark=1)

    def flags(self, user=None):
        res = self.as_user(user or self.admin).get(f'/api/hub/exams/{self.exam.id}/flags/')
        self.assertEqual(res.status_code, 200, res.content)
        return {f['kind']: f['text'] for f in res.data['flags']}

    def sheet(self, student, answers, **extra):
        rec = self.record(answers, student_id=str(student.pk), **extra)
        self.assertEqual(self.send(rec), [('saved', '')])

    def test_a_clean_exam_has_no_warnings(self):
        self.sheet(self.stu, {str(self.q.id): SECRET, str(self.q2.id): '4', str(self.q3.id): '6'})
        self.sheet(self.other, {str(self.q.id): SECRET, str(self.q2.id): '4', str(self.q3.id): '6'})
        self.assertEqual(self.flags(), {})          # the same right answers prove nothing

    def test_same_wrong_answers_are_flagged(self):
        wrong = {str(self.q.id): 'Mars', str(self.q2.id): '3', str(self.q3.id): '6'}
        self.sheet(self.stu, wrong)
        self.sheet(self.other, wrong)
        self.assertIn('(3 of 3)', self.flags()['similar_answers'])

    def test_after_the_end_and_clock_off(self):
        self.exam.end_time = timezone.now() - timedelta(minutes=10)
        self.exam.save()
        self.sheet(self.stu, {str(self.q.id): SECRET}, submitted_at=timezone.now().isoformat())
        Hub.objects.filter(pk=self.hub_id).update(clock_skew_seconds=-600)
        flags = self.flags()
        self.assertIn(self.stu.get_full_name() or self.stu.username, flags['after_end'])
        self.assertIn('10 minutes behind', flags['clock_off'])

    def test_a_broken_record_and_many_device_frees(self):
        self.sheet(self.stu, {str(self.q.id): SECRET})
        with override_settings(HUB_MODE=True):
            for _ in range(2):
                record('device_freed', exam_id=self.exam.id, student_id=self.stu.pk)
        log = entries()
        log[0]['at'] = (timezone.now() - timedelta(hours=1)).isoformat()      # changed after it was written
        receive_log(self.hub, log)
        flags = self.flags()
        self.assertIn('1 entry changed', flags['record_broken'])
        self.assertIn('(2 times)', flags['many_frees'])

    def test_new_pins_given_on_the_hub_are_listed(self):
        self.sheet(self.stu, {str(self.q.id): SECRET})
        with override_settings(HUB_MODE=True):
            record('new_pin', exam_id=self.exam.id, student_id=self.stu.pk)
        receive_log(self.hub, entries())
        self.assertIn(self.stu.get_full_name() or self.stu.username, self.flags()['new_pins'])

    def test_opening_with_the_clock_off_is_listed(self):
        self.sheet(self.stu, {str(self.q.id): SECRET})
        with override_settings(HUB_MODE=True):
            record('clock_override', exam_id=self.exam.id, skew_seconds=-900)
        receive_log(self.hub, entries())
        self.assertIn('15 minutes behind', self.flags()['clock_override'])

    def test_only_this_schools_admins_see_warnings(self):
        self.assertEqual(self.as_user(self.teacher).get(f'/api/hub/exams/{self.exam.id}/flags/').status_code, 403)
        from apps.schools.models import School
        elsewhere = School.objects.create(name='Other', subdomain='other-hub-flags')
        other_admin = self._user('flags-elsewhere', 'school_admin', elsewhere)
        self.assertEqual(self.as_user(other_admin).get(f'/api/hub/exams/{self.exam.id}/flags/').status_code, 404)


SECRET = 'Jupiter-is-the-answer'
