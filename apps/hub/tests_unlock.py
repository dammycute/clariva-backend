"""Hub Lite milestone 4: exam teacher and codes (cloud), the two-code unlock, loading the pack, and no scores on
the hub."""
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import Exam, ExamSession, Question

from .models import ExamUnlockCodes, HubIdentity, HubPack, HubPin, HubUnlockLog
from .sync import sync_packs
from .tests_packs import PackBase
from .unlock import UnlockError, set_officer, unlock_exam


class CodesTest(PackBase):

    def setUp(self):
        super().setUp()
        self.principal = self._user('princ', 'principal', self.school)

    def pick(self, user, teacher_id=None):
        return self.as_user(user).put(f'/api/hub/exams/{self.exam.id}/officer/',
                                      {'officer': str(teacher_id or self.teacher.pk)}, format='json')

    def test_admin_picks_a_teacher_and_each_holder_sees_only_their_code(self):
        res = self.pick(self.admin)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['officer']['id'], str(self.teacher.pk))
        codes = ExamUnlockCodes.objects.get(exam=self.exam)
        mine = self.as_user(self.teacher).get('/api/hub/my-codes/').data['codes']
        self.assertEqual([(c['as'], c['code']) for c in mine], [('exam teacher', codes.officer_code)])
        theirs = self.as_user(self.principal).get('/api/hub/my-codes/').data['codes']
        self.assertEqual([(c['as'], c['code']) for c in theirs], [('principal', codes.principal_code)])
        self.assertEqual(self.as_user(self.admin).get('/api/hub/my-codes/').data['codes'], [])  # a principal exists
        self.assertEqual(self.as_user(self.stu).get('/api/hub/my-codes/').data['codes'], [])

    def test_without_a_principal_the_admin_holds_the_first_code(self):
        self.principal.delete()
        self.pick(self.admin)
        rows = self.as_user(self.admin).get('/api/hub/my-codes/').data['codes']
        self.assertEqual([r['as'] for r in rows], ['principal'])

    def test_only_admins_pick_and_only_a_teacher_of_the_school(self):
        self.assertEqual(self.pick(self.teacher).status_code, 403)
        other_teacher = self._user('kt', 'teacher', self.other)
        self.assertEqual(self.pick(self.admin, other_teacher.pk).status_code, 400)
        self.assertEqual(self.pick(self.admin, self.stu.pk).status_code, 400)
        self.assertEqual(self.as_user(self.other_admin).get(f'/api/hub/exams/{self.exam.id}/officer/').status_code, 404)

    def test_a_new_teacher_gets_a_new_code_and_the_pack_a_new_version(self):
        from .packs import current_pack
        self.pick(self.admin)
        first = ExamUnlockCodes.objects.get(exam=self.exam)
        v1, _ = current_pack(self.exam)
        other = self._user('t2', 'teacher', self.school)
        self.pick(self.admin, other.pk)
        second = ExamUnlockCodes.objects.get(exam=self.exam)
        self.assertNotEqual(first.officer_code, second.officer_code)
        self.assertEqual(first.principal_code, second.principal_code)
        self.assertEqual(current_pack(Exam.objects.get(pk=self.exam.pk))[0].version, v1.version + 1)
        self.assertEqual(self.as_user(self.teacher).get('/api/hub/my-codes/').data['codes'], [])

    def test_codes_are_stored_encrypted_and_not_in_the_pack(self):
        self.pick(self.admin)
        codes = ExamUnlockCodes.objects.get(exam=self.exam)
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute('SELECT principal_code, officer_code FROM hub_examunlockcodes')
            stored = ' '.join(str(v) for v in cur.fetchone())
        self.assertNotIn(codes.principal_code, stored)
        res = self.hub_get(f'/api/hub/packs/{self.exam.id}/')
        text = json.dumps(res.data)
        self.assertNotIn(codes.principal_code, text)
        self.assertNotIn(codes.officer_code, text)
        self.assertTrue(res.data['unlock']['wrapped'])


@override_settings(HUB_MODE=True)
class OpenExamBase(PackBase):
    """A hub with one locked exam pack and one student, set up for the unlock tests. Cloud and hub share the test
    database here, as in the other hub tests."""

    def setUp(self):
        super().setUp()
        self.exam.start_time = timezone.now() + timedelta(minutes=10)
        self.exam.save()
        Question.objects.create(school=self.school, exam=self.exam, body='2 + 2?', question_type='mcq',
                                options=['3', '4'], correct_answer='B', image_url='https://img.example.com/a.png')
        self.codes = set_officer(self.exam, self.teacher)
        self.pin = self.as_user(self.admin).post(f'/api/hub/exams/{self.exam.id}/slips/', {}, format='json').data['slips'][0]['pin']
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')

        def fake_call(method, path, payload=None):
            res = self.hub_get(path)
            self.assertEqual(res.status_code, 200, res.content)
            return res.data
        picture = mock.Mock(status_code=200, is_redirect=False, headers={'Content-Type': 'image/png'})
        picture.raw.read.return_value = b'PNG-BYTES'
        for target, kw in (('apps.hub.sync.call', {'side_effect': fake_call}),
                           ('apps.hub.packs._public_address', {'return_value': True}),
                           ('apps.hub.packs.requests.get', {'return_value': picture})):
            patcher = mock.patch(target, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        import tempfile
        self.media = tempfile.mkdtemp()
        media = override_settings(HUB_MEDIA_DIR=__import__('pathlib').Path(self.media))
        media.enable()
        self.addCleanup(media.disable)
        sync_packs()
        # On a real hub the questions only exist once opened; here the cloud's rows share the database.
        self.exam_id = self.exam.id

    def unlock(self, principal=None, teacher=None, now=None):
        return unlock_exam(self.exam_id, principal or self.codes.principal_code, teacher or self.codes.officer_code,
                           now=now)

    def local(self, path, body=None):
        client = APIClient()
        url = f'/api/hub/local/exams/{self.exam_id}/{path}'
        return client.post(url, body or {}, format='json')

    def get_pass(self):
        res = self.local('unlock/', {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code})
        self.assertEqual(res.status_code, 200, res.content)
        return res.data['pass']


@override_settings(HUB_MODE=True)
class UnlockTest(OpenExamBase):
    def test_both_codes_open_it_and_load_everything_without_keys(self):
        Question.objects.filter(exam=self.exam).delete()          # as on a real hub: nothing until opened
        HubPin.objects.all().delete()
        pack = self.unlock()
        self.assertIsNotNone(pack.unlocked_at)
        questions = list(Question.objects.filter(exam_id=self.exam_id))
        self.assertEqual(len(questions), 2)
        self.assertTrue(all(q.correct_answer == '' for q in questions))
        pictured = [q for q in questions if q.image_url]
        self.assertTrue(pictured[0].image_url.startswith('/hub-media/'))
        self.assertEqual(HubPin.objects.filter(exam_id=self.exam_id).count(), 1)
        log = HubUnlockLog.objects.get()
        self.assertEqual(log.officer_name, self.teacher.get_full_name() or self.teacher.username)
        self.assertEqual(Exam.objects.get(pk=self.exam_id).release_mode, 'manual')

    def test_one_code_alone_or_swapped_codes_do_not_open_it(self):
        for p, t in ((self.codes.principal_code, 'AAAA-BBBB'), ('AAAA-BBBB', self.codes.officer_code),
                     (self.codes.officer_code, self.codes.principal_code)):
            with self.assertRaisesMessage(UnlockError, 'codes are wrong'):
                self.unlock(p, t)
        self.assertIsNone(HubPack.objects.get().unlocked_at)

    def test_codes_typed_loosely_still_work(self):
        self.unlock(self.codes.principal_code.lower().replace('-', ' '), self.codes.officer_code.replace('-', ''))
        self.assertIsNotNone(HubPack.objects.get().unlocked_at)

    def test_five_wrong_tries_block_for_fifteen_minutes(self):
        for _ in range(5):
            with self.assertRaises(UnlockError):
                self.unlock(teacher='AAAA-BBBB')
        with self.assertRaisesMessage(UnlockError, 'Too many wrong codes'):
            self.unlock()
        self.unlock(now=timezone.now() + timedelta(minutes=16))
        self.assertIsNotNone(HubPack.objects.get().unlocked_at)

    def test_wrong_codes_from_one_device_do_not_lock_out_the_exam_teacher_on_the_laptop(self):
        """Review 20 Dec P4: the block was per exam, so anyone on the Wi-Fi could lock the teacher out for 15 minutes."""
        phone = {'REMOTE_ADDR': '192.168.0.77'}
        for _ in range(5):
            res = APIClient().post(f'/api/hub/local/exams/{self.exam_id}/unlock/',
                                   {'principal': 'AAAA-BBBB', 'teacher': 'CCCC-DDDD'}, format='json', **phone)
            self.assertEqual(res.status_code, 400)
        blocked = APIClient().post(f'/api/hub/local/exams/{self.exam_id}/unlock/',
                                   {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code},
                                   format='json', **phone)
        self.assertIn('Too many wrong codes', blocked.data['detail'])        # that phone is blocked, even with right codes
        teacher = self.local('unlock/', {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code})
        self.assertEqual(teacher.status_code, 200, teacher.content)           # the laptop is not
        self.assertIn('pass', teacher.data)

    def test_a_second_phone_is_counted_on_its_own(self):
        for address, tries in (('192.168.0.77', 5), ('192.168.0.78', 4)):
            for _ in range(tries):
                APIClient().post(f'/api/hub/local/exams/{self.exam_id}/unlock/',
                                 {'principal': 'AAAA-BBBB', 'teacher': 'CCCC-DDDD'}, format='json', REMOTE_ADDR=address)
        from .models import HubUnlockTry
        tries = {t.device: (t.failed, t.blocked_until is not None) for t in HubUnlockTry.objects.all()}
        self.assertEqual(tries, {'192.168.0.77': (0, True), '192.168.0.78': (4, False)})

    def test_the_laptop_itself_is_still_limited_to_five_wrong_tries(self):
        for _ in range(5):
            self.assertEqual(self.local('unlock/', {'principal': 'AAAA-BBBB', 'teacher': 'CCCC-DDDD'}).status_code, 400)
        res = self.local('unlock/', {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code})
        self.assertIn('Too many wrong codes', res.data['detail'])

    def test_forwarded_for_headers_cannot_pick_the_device(self):
        """Someone on the Wi-Fi cannot claim to be the laptop, or another phone, to dodge or cause a block."""
        for _ in range(5):
            APIClient().post(f'/api/hub/local/exams/{self.exam_id}/unlock/', {'principal': 'AAAA-BBBB', 'teacher': 'CCCC-DDDD'},
                             format='json', REMOTE_ADDR='192.168.0.77', HTTP_X_FORWARDED_FOR='127.0.0.1')
        from .models import HubUnlockTry
        self.assertEqual(list(HubUnlockTry.objects.values_list('device', flat=True)), ['192.168.0.77'])
        self.assertEqual(self.local('unlock/', {'principal': self.codes.principal_code,
                                                'teacher': self.codes.officer_code}).status_code, 200)

    def test_only_inside_the_time_window(self):
        with self.assertRaisesMessage(UnlockError, '30 minutes before'):
            self.unlock(now=self.exam.start_time - timedelta(minutes=31))
        with self.assertRaisesMessage(UnlockError, 'has ended'):
            self.unlock(now=self.exam.end_time + timedelta(seconds=1))
        self.unlock(now=self.exam.start_time - timedelta(minutes=29))

    def test_no_teacher_picked_means_no_unlock(self):
        HubPack.objects.update(unlock_wrapped='')
        with self.assertRaisesMessage(UnlockError, 'No teacher has been picked'):
            self.unlock()

    def test_an_opened_exam_is_frozen_on_the_hub(self):
        self.unlock()
        self.q.body = 'Changed after opening'
        self.q.save()
        self.assertEqual(sync_packs().kept_frozen, ['Science test'])

    def test_student_sits_it_and_sees_no_score(self):
        self.unlock(now=timezone.now())
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        token = APIClient().post('/api/auth/student-login/', {'student_id': 'Q001', 'password': self.pin},
                                 format='json').data['access']
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        listed = client.get('/api/exams/exams/').data
        rows = listed['results'] if isinstance(listed, dict) else listed
        self.assertEqual([r['title'] for r in rows], ['Science test'])
        started = client.post(f'/api/exams/exams/{self.exam_id}/start/')
        self.assertEqual(started.status_code, 200, started.content)
        self.assertNotIn('correct_answer', json.dumps(started.data))
        answers = {q['id']: 'Jupiter' for q in started.data['questions']}
        done = client.post(f'/api/exams/sessions/{started.data["session_id"]}/submit/', {'answers': answers},
                           format='json')
        self.assertEqual(done.status_code, 200, done.content)
        self.assertTrue(done.data['held'])
        self.assertNotIn('score', done.data)
        session = ExamSession.objects.get(pk=started.data['session_id'])
        self.assertIsNone(session.score)
        self.assertEqual(session.answers, answers)

    def test_a_pin_opens_only_its_own_exam(self):
        other = Exam.objects.create(school=self.school, title='Other', duration_mins=10, status='published')
        other.classes.add(self.cls)
        self.unlock()
        token = APIClient().post('/api/auth/student-login/', {'student_id': 'Q001', 'password': self.pin},
                                 format='json').data['access']
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.assertEqual(client.post(f'/api/exams/exams/{other.id}/start/').status_code, 404)


    # ── Milestone 5: the exam teacher's screens ──

    def test_the_screen_opens_the_exam_and_lists_it(self):
        listed = APIClient().get('/api/hub/local/exams/').data['exams']
        self.assertEqual([(e['title'], e['open']) for e in listed], [('Science test', False)])
        self.assertNotIn('code', json.dumps(listed, default=str).lower().replace('has_codes', ''))
        self.get_pass()
        self.assertTrue(APIClient().get('/api/hub/local/exams/').data['exams'][0]['open'])

    def test_wrong_codes_give_no_pass_even_once_open(self):
        self.get_pass()
        res = self.local('unlock/', {'principal': self.codes.principal_code, 'teacher': 'AAAA-BBBB'})
        self.assertEqual(res.status_code, 400)
        self.assertNotIn('pass', res.data)
        from .models import HubUnlockTry
        self.assertEqual(HubUnlockTry.objects.get().failed, 1)

    def test_room_needs_a_pass_for_this_exam(self):
        self.assertEqual(self.local('room/').status_code, 403)
        self.assertEqual(self.local('room/', {'pass': 'forged'}).status_code, 403)
        from .invigilate import make_pass
        other = make_pass('00000000-0000-0000-0000-000000000001')
        self.assertEqual(self.local('room/', {'pass': other}).status_code, 403)

    def test_room_shows_progress_and_never_a_score(self):
        token = self.get_pass()
        room = self.local('room/', {'pass': token}).data
        self.assertEqual([(s['admission_no'], s['state']) for s in room['students']], [('Q001', 'waiting')])
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        login = APIClient().post('/api/auth/student-login/', {'student_id': 'Q001', 'password': self.pin,
                                                              'device_id': 'phone-1'}, format='json')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {login.data["access"]}')
        self.assertEqual(self.local('room/', {'pass': token}).data['students'][0]['state'], 'signed_in')
        started = client.post(f'/api/exams/exams/{self.exam_id}/start/').data
        first = started['questions'][0]['id']
        client.post(f'/api/exams/sessions/{started["session_id"]}/save/', {'answers': {first: 'B'}},
                    format='json')
        row = self.local('room/', {'pass': token}).data['students'][0]
        self.assertEqual(row['state'], 'writing')
        self.assertEqual((row['answered'], row['total']), (1, 2))
        self.assertGreater(row['seconds_left'], 0)
        client.post(f'/api/exams/sessions/{started["session_id"]}/submit/', {'answers': {first: 'B'}}, format='json')
        data = self.local('room/', {'pass': token}).data
        self.assertEqual(data['students'][0]['state'], 'submitted')
        self.assertEqual(data['counts']['submitted'], 1)
        self.assertNotIn('score', json.dumps(data, default=str))

    def test_freeing_a_dead_device_lets_the_student_carry_on_elsewhere(self):
        token = self.get_pass()
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        login = lambda device: APIClient().post(  # noqa: E731
            '/api/auth/student-login/', {'student_id': 'Q001', 'password': self.pin, 'device_id': device},
            format='json')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {login("phone-1").data["access"]}')
        session_id = client.post(f'/api/exams/exams/{self.exam_id}/start/').data['session_id']
        self.assertEqual(login('phone-2').status_code, 409)            # the dead phone still holds the account
        self.assertEqual(self.local('free/', {'pass': token, 'student': str(self.stu.pk)}).data, {'freed': True})
        again = APIClient()
        again.credentials(HTTP_AUTHORIZATION=f'Bearer {login("phone-2").data["access"]}')
        resumed = again.post(f'/api/exams/exams/{self.exam_id}/start/')
        self.assertEqual(resumed.status_code, 200, resumed.content)
        self.assertEqual(resumed.data['session_id'], session_id)

    def test_a_new_pin_for_a_lost_slip_works_on_the_hub_at_once(self):
        from .models import HubLogEntry
        token = self.get_pass()
        login = lambda pin: APIClient().post(  # noqa: E731
            '/api/auth/student-login/', {'student_id': 'Q001', 'password': pin}, format='json')
        self.assertEqual(self.local('new-pin/', {'student': str(self.stu.pk)}).status_code, 403)
        self.assertEqual(self.local('new-pin/', {'pass': token, 'student': str(self.teacher.pk)}).status_code, 404)
        res = self.local('new-pin/', {'pass': token, 'student': str(self.stu.pk)})
        self.assertEqual(res.status_code, 200, res.content)
        pin = res.data['pin']
        self.assertEqual((len(pin), pin.isdigit()), (6, True))
        self.assertEqual(login(self.pin).status_code, 400)               # the lost slip stops working
        self.assertEqual(login(pin).status_code, 200)
        sync_packs()                                                     # the opened exam is kept, new PIN too
        self.assertEqual(login(pin).status_code, 200)
        self.assertTrue(HubLogEntry.objects.filter(kind='new_pin', student_id=self.stu.pk).exists())

    def test_clarriva_stops_new_slips_once_the_hub_has_opened_the_exam(self):
        from .chain import entries, receive_log
        from .models import Hub
        self.get_pass()                                                  # opens it: 'exam_opened' in the record
        url = f'/api/hub/exams/{self.exam.id}/slips/'
        self.assertFalse(self.as_user(self.admin).get(url).data['open_on_hub'])
        receive_log(Hub.objects.get(pk=self.hub_id), entries())
        self.assertTrue(self.as_user(self.admin).get(url).data['open_on_hub'])
        res = self.as_user(self.admin).post(url, {'replace': True}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('invigilator screen', res.data['detail'])

    def test_a_clock_far_off_holds_the_first_opening_until_the_teacher_says_go(self):
        from .chain import entries
        from .models import HubSyncState
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() + timedelta(minutes=5))
        HubPack.objects.update(start_time=timezone.now() + timedelta(minutes=5))
        HubSyncState.objects.create(clock_skew_seconds=-900)            # laptop 15 minutes behind Clarriva
        codes = {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code}
        res = self.local('unlock/', codes)
        self.assertEqual((res.status_code, res.data['code']), (400, 'clock_off'))
        self.assertIn('15 minutes behind', res.data['detail'])
        self.assertIsNone(HubPack.objects.get().unlocked_at)
        wrong = self.local('unlock/', {**codes, 'teacher': 'AAAA-BBBB', 'clock_ok': True})
        self.assertEqual(wrong.status_code, 400)                        # going on still needs both codes
        res = self.local('unlock/', {**codes, 'clock_ok': True})
        self.assertEqual(res.status_code, 200, res.content)
        override = [e for e in entries() if e['kind'] == 'clock_override']
        self.assertEqual(override[0]['detail'], {'skew_seconds': -900})
        self.assertEqual(self.local('unlock/', codes).status_code, 200)   # back in later: no clock question

    def test_a_small_clock_difference_does_not_hold_the_exam(self):
        from .models import HubSyncState
        HubPack.objects.update(start_time=timezone.now() + timedelta(minutes=5))
        HubSyncState.objects.create(clock_skew_seconds=200)
        res = self.local('unlock/', {'principal': self.codes.principal_code, 'teacher': self.codes.officer_code})
        self.assertEqual(res.status_code, 200, res.content)

    def test_a_pass_for_an_exam_no_longer_on_the_hub_asks_for_the_codes_again(self):
        from .invigilate import make_pass
        token = make_pass(self.exam_id)
        HubPack.objects.all().delete()
        res = self.local('room/', {'pass': token})
        self.assertEqual((res.status_code, res.data['code']), (403, 'no_pass'))

    def test_freeing_needs_the_pass_and_a_student_of_the_exam(self):
        token = self.get_pass()
        self.assertEqual(self.local('free/', {'student': str(self.stu.pk)}).status_code, 403)
        self.assertEqual(self.local('free/', {'pass': token, 'student': str(self.teacher.pk)}).status_code, 404)


class LocalScreensOffTheHubTest(PackBase):

    def test_the_hub_screens_do_not_exist_in_the_cloud(self):
        self.assertEqual(APIClient().get('/api/hub/local/exams/').status_code, 404)
        self.assertEqual(APIClient().post(f'/api/hub/local/exams/{self.exam.id}/unlock/', {}).status_code, 404)


@override_settings(HUB_MODE=True)
class HubMediaTest(PackBase):

    def test_pictures_are_served_sandboxed_and_never_outside_their_folder(self):
        import tempfile
        from pathlib import Path
        from config.hub import page
        from django.http import Http404
        from django.test import RequestFactory
        folder = Path(tempfile.mkdtemp())
        (folder / 'a.png').write_bytes(b'PNG')
        with override_settings(HUB_MEDIA_DIR=folder):
            res = page(RequestFactory().get('/hub-media/a.png'), 'hub-media/a.png')
            self.assertEqual(res['Content-Security-Policy'], 'sandbox')
            with self.assertRaises(Http404):
                page(RequestFactory().get('/'), 'hub-media/../settings.py')
