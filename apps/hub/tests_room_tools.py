"""Hub: the exam teacher can give more time, close the exam, and see the hub's health (written test-first).

Extend time: the exam teacher, with the exam pass, for the whole room or one student writing now; 1 to 15 minutes
a time; a reason is needed; every extension goes in the tamper log.
Close exam: every attempt still open is submitted with its saved answers; nobody can start or reopen; logged.
Health page: one page on the laptop, each check with a green, amber or red dot and a line on what to do.
"""
import json
import re
import shutil
from collections import namedtuple
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import Exam, ExamAnswer, ExamSession

from .models import HubIdentity, HubLogEntry, HubPack, HubSyncState
from .outbox import outbox
from .tests_packs import PackBase
from .tests_unlock import OpenExamBase

LAPTOP = {'REMOTE_ADDR': '127.0.0.1'}
PHONE = {'REMOTE_ADDR': '192.168.0.77'}


@override_settings(HUB_MODE=True)
class RoomToolsBase(OpenExamBase):
    """An exam on a hub with one student (Q001) who can sign in. Same set-up as the unlock tests."""

    def sign_in(self, device='phone-1'):
        client = APIClient()
        login = client.post('/api/auth/student-login/', {'student_id': 'Q001', 'password': self.pin,
                                                         'device_id': device}, format='json')
        self.assertEqual(login.status_code, 200, login.content)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {login.data["access"]}')
        return client

    def start_writing(self, answer='B'):
        """Open the exam, let Q001 start it and save one answer. Returns (pass, client, session)."""
        token = self.get_pass()
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        client = self.sign_in()
        started = client.post(f'/api/exams/exams/{self.exam_id}/start/')
        self.assertEqual(started.status_code, 200, started.content)
        first = started.data['questions'][0]['id']
        client.post(f'/api/exams/sessions/{started.data["session_id"]}/save/', {'answers': {first: answer}},
                    format='json')
        return token, client, ExamSession.objects.get(pk=started.data['session_id'])

    def log_kinds(self):
        return list(HubLogEntry.objects.order_by('seq').values_list('kind', flat=True))


class ExtendTimeTest(RoomToolsBase):

    def test_it_needs_the_pass_for_this_exam(self):
        token, _, session = self.start_writing()
        before = ExamSession.objects.get(pk=session.pk).deadline
        for body in ({}, {'pass': 'forged'}):
            res = self.local('extend/', {**body, 'minutes': 5, 'reason': 'Power cut'})
            self.assertEqual(res.status_code, 403)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).deadline, before)

    def test_the_whole_room_gets_more_time_and_the_window_moves_with_it(self):
        token, _, session = self.start_writing()
        deadline, window = ExamSession.objects.get(pk=session.pk).deadline, Exam.objects.get(pk=self.exam_id).end_time
        res = self.local('extend/', {'pass': token, 'minutes': 10, 'reason': 'Power cut at 9:10'})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['minutes'], 10)
        self.assertEqual(res.data['whole_room'], True)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).deadline, deadline + timedelta(minutes=10))
        self.assertEqual(Exam.objects.get(pk=self.exam_id).end_time, window + timedelta(minutes=10))
        self.assertEqual(HubPack.objects.get(exam_id=self.exam_id).end_time, window + timedelta(minutes=10))

    def test_one_student_gets_more_time_and_nobody_else_does(self):
        token, _, session = self.start_writing()
        deadline, window = ExamSession.objects.get(pk=session.pk).deadline, Exam.objects.get(pk=self.exam_id).end_time
        res = self.local('extend/', {'pass': token, 'minutes': 15, 'reason': 'Laptop restarted',
                                     'student': str(self.stu.pk)})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['whole_room'], False)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).deadline, deadline + timedelta(minutes=15))
        self.assertEqual(Exam.objects.get(pk=self.exam_id).end_time, window)          # the room's window is untouched

    def test_the_student_sees_the_new_time_on_their_next_save(self):
        token, client, session = self.start_writing()
        before = client.post(f'/api/exams/sessions/{session.pk}/save/', {'answers': {}}, format='json').data
        self.local('extend/', {'pass': token, 'minutes': 10, 'reason': 'Power cut'})
        after = client.post(f'/api/exams/sessions/{session.pk}/save/', {'answers': {}}, format='json').data
        self.assertGreaterEqual(after['time_remaining'] - before['time_remaining'], 595)

    def test_only_1_to_15_whole_minutes_are_allowed(self):
        token, _, session = self.start_writing()
        deadline = ExamSession.objects.get(pk=session.pk).deadline
        for minutes in (0, -5, 16, 60, 2.5, '5', 'ten', None, True):
            res = self.local('extend/', {'pass': token, 'minutes': minutes, 'reason': 'Power cut'})
            self.assertEqual(res.status_code, 400, minutes)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).deadline, deadline)
        self.assertNotIn('time_extended', self.log_kinds())

    def test_a_reason_is_needed(self):
        token, _, session = self.start_writing()
        for reason in (None, '', '   '):
            res = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': reason})
            self.assertEqual(res.status_code, 400)
        self.assertNotIn('time_extended', self.log_kinds())

    def test_a_student_who_is_not_writing_cannot_be_given_time(self):
        token = self.get_pass()
        res = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Late', 'student': str(self.stu.pk)})
        self.assertEqual(res.status_code, 409)                         # in the exam, but has not started
        other = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Late',
                                       'student': str(self.not_in_class.pk)})
        self.assertEqual(other.status_code, 404)                       # not in this exam at all

    def test_a_submitted_attempt_is_not_reopened_by_more_time(self):
        token, client, session = self.start_writing()
        client.post(f'/api/exams/sessions/{session.pk}/submit/', {'answers': {}}, format='json')
        res = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Oops', 'student': str(self.stu.pk)})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).status, 'submitted')

    def test_a_closed_exam_cannot_be_extended(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        res = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Too late'})
        self.assertEqual(res.status_code, 409)

    def test_time_that_ran_out_a_moment_ago_counts_from_now_not_from_the_old_end(self):
        token, _, session = self.start_writing()
        ExamSession.objects.filter(pk=session.pk).update(deadline=timezone.now() - timedelta(seconds=20))
        self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Slow network', 'student': str(self.stu.pk)})
        left = (ExamSession.objects.get(pk=session.pk).deadline - timezone.now()).total_seconds()
        self.assertGreater(left, 280)

    def test_every_extension_is_in_the_tamper_log_with_its_reason(self):
        token, _, _ = self.start_writing()
        self.local('extend/', {'pass': token, 'minutes': 10, 'reason': 'Power cut at 9:10'})
        self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'Fire drill', 'student': str(self.stu.pk)})
        rows = list(HubLogEntry.objects.filter(kind='time_extended').order_by('seq'))
        self.assertEqual([(r.detail['minutes'], r.detail['reason'], r.detail['whole_room']) for r in rows],
                         [(10, 'Power cut at 9:10', True), (5, 'Fire drill', False)])
        self.assertEqual(rows[1].student_id, self.stu.pk)

    def test_a_very_long_reason_is_cut_not_refused(self):
        token, _, _ = self.start_writing()
        res = self.local('extend/', {'pass': token, 'minutes': 5, 'reason': 'x' * 5000})
        self.assertEqual(res.status_code, 200)
        self.assertLessEqual(len(HubLogEntry.objects.get(kind='time_extended').detail['reason']), 300)

    def test_a_student_cannot_extend_their_own_time(self):
        _, client, session = self.start_writing()
        deadline = ExamSession.objects.get(pk=session.pk).deadline
        res = client.post(f'/api/hub/local/exams/{self.exam_id}/extend/', {'minutes': 15, 'reason': 'More please'},
                          format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).deadline, deadline)


class CloseExamTest(RoomToolsBase):

    def test_it_needs_the_pass_for_this_exam(self):
        self.start_writing()
        for body in ({}, {'pass': 'forged'}):
            self.assertEqual(self.local('close/', body).status_code, 403)
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'published')

    def test_every_open_attempt_is_submitted_with_its_saved_answers(self):
        token, _, session = self.start_writing(answer='B')
        res = self.local('close/', {'pass': token})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data, {'closed': True, 'submitted': 1})
        done = ExamSession.objects.get(pk=session.pk)
        self.assertEqual((done.status, done.auto_submitted), ('submitted', True))
        self.assertEqual(ExamAnswer.objects.get(session=done).answer, 'B')
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'closed')
        self.assertEqual(len(outbox()), 1)                             # it goes to Clarriva with the other results

    def test_nobody_can_start_afterwards_and_the_codes_do_not_reopen_it(self):
        token = self.get_pass()
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        client = self.sign_in()
        self.local('close/', {'pass': token})
        self.assertEqual(client.post(f'/api/exams/exams/{self.exam_id}/start/').status_code, 403)
        self.get_pass()                                                # the teacher types the codes again
        self.assertEqual(client.post(f'/api/exams/exams/{self.exam_id}/start/').status_code, 403)
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'closed')

    def test_closing_twice_changes_nothing_and_is_logged_once(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        again = self.local('close/', {'pass': token})
        self.assertEqual(again.data, {'closed': True, 'submitted': 0})
        self.assertEqual(self.log_kinds().count('exam_closed'), 1)

    def test_the_log_says_how_many_were_submitted(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        self.assertEqual(HubLogEntry.objects.get(kind='exam_closed').detail['submitted'], 1)

    def test_the_room_screen_shows_everyone_as_done(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        room = self.local('room/', {'pass': token}).data
        self.assertEqual(room['counts']['submitted'], 1)
        self.assertEqual(room['closed'], True)

    def test_a_student_cannot_close_the_exam(self):
        _, client, _ = self.start_writing()
        res = client.post(f'/api/hub/local/exams/{self.exam_id}/close/', {}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'published')


APP_DIR = Path(__file__).resolve().parents[2]


@override_settings(HUB_MODE=True)
class HealthPageTest(OpenExamBase):

    def health(self, **extra):
        return APIClient().get('/api/hub/local/health/', **(extra or LAPTOP))

    def paired(self):
        return HubIdentity.objects.get()

    def items(self, **extra):
        return {i['key']: i for i in self.health(**extra).data['items']}

    def sync_ok(self, minutes_ago=1, skew=0):
        HubSyncState.objects.update_or_create(pk=1, defaults={
            'last_try_at': timezone.now() - timedelta(minutes=minutes_ago),
            'last_ok_at': timezone.now() - timedelta(minutes=minutes_ago),
            'clock_skew_seconds': skew, 'clock_checked_at': timezone.now()})

    def test_only_the_laptop_may_see_it(self):
        self.assertEqual(self.health().status_code, 200)
        self.assertEqual(self.health(**PHONE).status_code, 403)
        self.assertEqual(APIClient().get('/api/hub/local/health/', HTTP_X_FORWARDED_FOR='127.0.0.1',
                                         **PHONE).status_code, 403)

    @override_settings(HUB_MODE=False)
    def test_it_does_not_exist_off_the_hub(self):
        self.assertEqual(self.health().status_code, 404)

    def test_every_check_has_a_dot_and_says_what_to_do(self):
        self.sync_ok()
        data = self.health().data
        self.assertEqual([i['key'] for i in data['items']],
                         ['paired', 'sync', 'results', 'clock', 'exams', 'disk', 'version', 'devices'])
        for item in data['items']:
            self.assertIn(item['level'], ('green', 'amber', 'red'))
            self.assertTrue(item['label'] and item['value'])
            if item['level'] != 'green':
                self.assertTrue(item['advice'], item['key'])
        self.assertIn(data['level'], ('green', 'amber', 'red'))

    def test_a_well_hub_is_green_all_through(self):
        self.sync_ok()
        with mock.patch('apps.hub.health.shutil.disk_usage', return_value=namedtuple('u', 'total used free')(
                500 * 2**30, 100 * 2**30, 400 * 2**30)):
            data = self.health().data
        self.assertEqual(data['level'], 'green', [(i['key'], i['level']) for i in data['items']])

    def test_not_paired_is_red(self):
        HubIdentity.objects.all().delete()
        self.assertEqual(self.items()['paired']['level'], 'red')
        self.assertEqual(self.health().data['level'], 'red')

    def test_sync_is_green_when_recent_amber_when_old_and_red_when_never(self):
        self.assertEqual(self.items()['sync']['level'], 'red')
        self.sync_ok(minutes_ago=5)
        self.assertEqual(self.items()['sync']['level'], 'green')
        self.sync_ok(minutes_ago=60 * 5)
        self.assertEqual(self.items()['sync']['level'], 'amber')

    def test_a_failed_try_after_the_last_good_one_is_amber_with_a_line_to_follow(self):
        self.sync_ok(minutes_ago=30)
        HubSyncState.objects.update(last_try_at=timezone.now(), last_error='Could not reach Clarriva.')
        item = self.items()['sync']
        self.assertEqual(item['level'], 'amber')
        self.assertIn('internet', item['advice'].lower())

    def test_waiting_results_are_amber_and_ones_needing_attention_are_red(self):
        from .models import HubResultSent
        from .outbox import attempt_record
        self.assertEqual(self.items()['results']['level'], 'green')
        session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                             started_at=timezone.now(), submitted_at=timezone.now())
        self.assertEqual(self.items()['results']['level'], 'amber')
        HubResultSent.objects.create(session_id=session.pk, content_hash=attempt_record(session)['content_hash'],
                                     refused='This student was not given a slip for this exam.')
        item = self.items()['results']
        self.assertEqual(item['level'], 'red')
        self.assertIn('attention', item['value'].lower())

    def test_a_wrong_clock_is_red_and_one_never_checked_is_amber(self):
        self.assertEqual(self.items()['clock']['level'], 'amber')
        self.sync_ok(skew=0)
        self.assertEqual(self.items()['clock']['level'], 'green')
        self.sync_ok(skew=600)
        item = self.items()['clock']
        self.assertEqual(item['level'], 'red')
        self.assertTrue(item['advice'])

    def test_no_exams_is_amber_and_it_counts_opened_ones(self):
        item = self.items()['exams']
        self.assertEqual((item['level'], item['value']), ('green', '1 on this laptop, 0 opened'))
        HubPack.objects.all().delete()
        self.assertEqual(self.items()['exams']['level'], 'amber')

    def test_low_disk_space_is_amber_and_very_low_is_red(self):
        usage = namedtuple('u', 'total used free')
        for free_gb, level in ((50, 'green'), (3, 'amber'), (0.5, 'red')):
            with mock.patch('apps.hub.health.shutil.disk_usage',
                            return_value=usage(500 * 2**30, 0, int(free_gb * 2**30))):
                self.assertEqual(self.items()['disk']['level'], level, free_gb)

    def test_a_disk_that_cannot_be_read_is_amber_not_an_error(self):
        with mock.patch('apps.hub.health.shutil.disk_usage', side_effect=OSError):
            self.assertEqual(self.items()['disk']['level'], 'amber')

    def test_the_version_matches_the_installer(self):
        iss = (APP_DIR / 'hub_app' / 'windows' / 'installer' / 'clarriva-hub.iss').read_text(encoding='utf-8')
        installer = re.search(r'^AppVersion=(\S+)', iss, re.M).group(1)
        self.assertEqual(self.items()['version']['value'], installer)

    def test_it_counts_the_devices_students_are_signed_in_on_now(self):
        self.get_pass()                                                # opening the exam gives its students PINs
        self.assertEqual(self.items()['devices']['value'], '0 signed in')
        self.stu.session_device = 'phone-1'
        self.stu.save(update_fields=['session_device'])
        self.assertEqual(self.items()['devices']['value'], '1 signed in')

    def test_it_shows_no_names_codes_or_keys(self):
        self.sync_ok()
        text = json.dumps(self.health().data, default=str)
        self.assertNotIn(self.paired().private_key, text)
        self.assertNotIn(self.stu.get_full_name() or self.stu.username, text)
        self.assertNotIn(self.pin, text)
