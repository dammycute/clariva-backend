"""Live classes: who may join, the limits, attendance, recording and LiveKit's signed webhook."""
import base64
import hashlib
import json
import time
from datetime import timedelta
from unittest import mock

import jwt
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.schools.centres import TUTORIAL_CENTRE
from apps.schools.models import School
from apps.students.models import StudentProfile

from .models import LiveClass, LiveClassAttendance

KEYS = dict(LIVEKIT_URL='wss://test.livekit.cloud', LIVEKIT_API_KEY='APIkey', LIVEKIT_API_SECRET='s' * 40,
            LIVECLASS_MONTHLY_MINUTES=0, R2_ACCOUNT_ID='', R2_ACCESS_KEY_ID='', R2_SECRET_ACCESS_KEY='', R2_BUCKET='')


@override_settings(**KEYS)
class LiveBase(TestCase):

    def setUp(self):
        self.centre = School.objects.create(name='Bright', subdomain='bright-lc', school_type=TUTORIAL_CENTRE)
        self.batch = Class.objects.create(school=self.centre, name='JAMB Morning')
        self.other_batch = Class.objects.create(school=self.centre, name='WAEC Evening')
        self.admin = self.user('admin', 'school_admin')
        self.tutor = self.user('tutor', 'teacher')
        self.other_tutor = self.user('tutor2', 'teacher')
        self.student = self.student_in('stu', self.batch)
        self.outsider = self.student_in('out', self.other_batch)
        self.live = LiveClass.objects.create(school=self.centre, batch=self.batch, title='Physics: Waves',
                                             tutor=self.tutor, starts_at=timezone.now())

    def user(self, name, role, school=None):
        return User.objects.create_user(username=name, email=f'{name}@x.test', password='Strong-pass-123',
                                        role=role, school=school or self.centre, first_name=name, last_name='Obi')

    def student_in(self, name, batch):
        u = self.user(name, 'student')
        StudentProfile.objects.create(user=u, school=self.centre, class_group=batch)
        return u

    def as_(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    def post(self, user, what, live=None):
        return self.as_(user).post(f'/api/liveclass/classes/{(live or self.live).pk}/{what}/')

    def go_live(self):
        self.live.status, self.live.started_at = LiveClass.LIVE, timezone.now()
        self.live.save()


class ScheduleTest(LiveBase):

    def test_a_tutor_schedules_their_own_class_and_students_see_only_their_batch(self):
        res = self.as_(self.tutor).post('/api/liveclass/classes/', {
            'batch': str(self.other_batch.pk), 'title': 'Chemistry', 'starts_at': timezone.now().isoformat(),
            'minutes': 60}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['tutor'], str(self.tutor.pk))
        titles = [c['title'] for c in self.as_(self.student).get('/api/liveclass/classes/').json()['results']]
        self.assertEqual(titles, ['Physics: Waves'])
        self.assertNotIn('room', res.json())

    def test_students_cannot_schedule_and_schools_have_no_live_classes(self):
        res = self.as_(self.student).post('/api/liveclass/classes/', {'batch': str(self.batch.pk), 'title': 'x',
                                                                      'starts_at': timezone.now().isoformat()})
        self.assertEqual(res.status_code, 403)
        school = School.objects.create(name='Queens', subdomain='queens-lc', school_type='Secondary')
        self.assertEqual(self.as_(self.user('sadmin', 'school_admin', school)).get('/api/liveclass/classes/').status_code, 403)

    def test_a_class_is_15_to_120_minutes(self):
        res = self.as_(self.admin).post('/api/liveclass/classes/', {
            'batch': str(self.batch.pk), 'title': 'Long', 'starts_at': timezone.now().isoformat(), 'minutes': 300},
            format='json')
        self.assertEqual(res.status_code, 400)

    def test_only_its_tutor_or_an_admin_starts_it(self):
        self.assertEqual(self.post(self.other_tutor, 'start').status_code, 403)
        self.assertEqual(self.post(self.tutor, 'start').status_code, 200)
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, 'live')


class JoinTest(LiveBase):

    def test_a_student_of_the_batch_gets_a_microphone_only_pass_for_this_room(self):
        self.go_live()
        res = self.post(self.student, 'join')
        self.assertEqual(res.status_code, 200, res.content)
        claims = jwt.decode(res.json()['token'], KEYS['LIVEKIT_API_SECRET'], algorithms=['HS256'])
        self.assertEqual(claims['video']['room'], self.live.room)
        self.assertEqual(claims['video']['canPublishSources'], ['microphone'])
        self.assertNotIn('roomAdmin', claims['video'])
        self.assertEqual(claims['sub'], str(self.student.pk))
        tutor = jwt.decode(self.post(self.tutor, 'join').json()['token'], KEYS['LIVEKIT_API_SECRET'], algorithms=['HS256'])
        self.assertTrue(tutor['video']['roomAdmin'])

    def test_another_batch_a_parent_or_a_class_not_live_gets_nothing(self):
        self.assertEqual(self.post(self.student, 'join').status_code, 400)          # not started
        self.go_live()
        self.assertEqual(self.post(self.outsider, 'join').status_code, 403)
        self.assertEqual(self.post(self.user('par', 'parent'), 'join').status_code, 403)
        other = School.objects.create(name='Other', subdomain='other-lc', school_type=TUTORIAL_CENTRE)
        self.assertEqual(self.post(self.user('far', 'teacher', other), 'join').status_code, 404)

    @override_settings(LIVECLASS_MAX_STUDENTS=1)
    def test_a_full_class_refuses_new_students_but_lets_one_back_in(self):
        self.go_live()
        self.assertEqual(self.post(self.student, 'join').status_code, 200)
        late = self.student_in('late', self.batch)
        self.assertEqual(self.post(late, 'join').status_code, 400)
        self.assertEqual(self.post(self.student, 'join').status_code, 200)         # reconnecting is fine

    @override_settings(LIVEKIT_URL='')
    def test_without_livekit_keys_it_says_so(self):
        self.assertEqual(self.post(self.tutor, 'start').status_code, 503)


class LimitTest(LiveBase):

    def test_the_centre_gets_two_hours_a_day(self):
        now = timezone.now()
        LiveClass.objects.create(school=self.centre, batch=self.batch, title='Earlier', starts_at=now,
                                 status='ended', started_at=now - timedelta(minutes=125), ended_at=now - timedelta(minutes=1))
        if timezone.localtime(now - timedelta(minutes=125)).date() != timezone.localtime(now).date():
            self.skipTest('Too close to midnight for this test.')
        res = self.post(self.tutor, 'start')
        self.assertEqual(res.status_code, 400)
        self.assertIn('120 minutes', res.json()['error'])

    @override_settings(LIVECLASS_MONTHLY_MINUTES=60)
    def test_new_classes_stop_before_the_monthly_minutes_run_out(self):
        other = LiveClass.objects.create(school=self.centre, batch=self.batch, title='Old', starts_at=timezone.now())
        LiveClassAttendance.objects.create(live_class=other, user=self.student, first_joined_at=timezone.now(),
                                           seconds=61 * 60)
        self.assertEqual(self.post(self.tutor, 'start').status_code, 503)


class AttendanceTest(LiveBase):

    def test_time_inside_adds_up_over_reconnects_and_the_tutor_sees_it(self):
        self.go_live()
        self.post(self.student, 'join')
        att = LiveClassAttendance.objects.get(user=self.student)
        att.in_room_since = timezone.now() - timedelta(minutes=10)
        att.save()
        self.post(self.student, 'leave')
        self.post(self.student, 'join')
        att.refresh_from_db()
        att.in_room_since = timezone.now() - timedelta(minutes=5)
        att.save()
        self.post(self.tutor, 'end')                                    # ending closes everyone's time
        rows = {r['name']: r for r in self.as_(self.tutor).get(f'/api/liveclass/classes/{self.live.pk}/attendance/').json()['students']}
        self.assertEqual((rows['stu Obi']['present'], rows['stu Obi']['minutes']), (True, 15))
        self.assertFalse(rows.get('out Obi'))                           # another batch is not listed
        self.assertEqual(self.as_(self.student).get(f'/api/liveclass/classes/{self.live.pk}/attendance/').status_code, 403)


def signed(body, secret=KEYS['LIVEKIT_API_SECRET']):
    digest = base64.b64encode(hashlib.sha256(body).digest()).decode()
    now = int(time.time())
    return 'Bearer ' + jwt.encode({'iss': KEYS['LIVEKIT_API_KEY'], 'sha256': digest, 'nbf': now, 'exp': now + 60},
                                  secret, algorithm='HS256')


class WebhookTest(LiveBase):

    def send(self, event, secret=KEYS['LIVEKIT_API_SECRET']):
        body = json.dumps(event).encode()
        return APIClient().post('/api/liveclass/webhook/', body, content_type='application/webhook+json',
                                HTTP_AUTHORIZATION=signed(body, secret))

    def test_join_and_leave_events_keep_attendance(self):
        self.go_live()
        room = {'name': self.live.room}
        self.assertEqual(self.send({'event': 'participant_joined', 'room': room,
                                    'participant': {'identity': str(self.student.pk)}}).status_code, 200)
        self.assertIsNotNone(LiveClassAttendance.objects.get(user=self.student).in_room_since)
        self.send({'event': 'participant_left', 'room': room, 'participant': {'identity': str(self.student.pk)}})
        self.assertIsNone(LiveClassAttendance.objects.get(user=self.student).in_room_since)

    def test_a_saved_recording_is_kept_and_a_closed_room_ends_the_class(self):
        self.go_live()
        self.send({'event': 'egress_ended', 'egressInfo': {'roomName': self.live.room, 'status': 'EGRESS_COMPLETE',
                                                           'fileResults': [{'filename': 'x.mp4'}]}})
        self.send({'event': 'room_finished', 'room': {'name': self.live.room}})
        self.live.refresh_from_db()
        self.assertEqual((self.live.status, self.live.recording_key), ('ended', f'liveclass/{self.live.room}.mp4'))

    def test_a_wrong_signature_or_a_changed_body_is_refused(self):
        self.go_live()
        event = {'event': 'room_finished', 'room': {'name': self.live.room}}
        self.assertEqual(self.send(event, secret='w' * 40).status_code, 401)
        body = json.dumps(event).encode()
        res = APIClient().post('/api/liveclass/webhook/', body + b' ', content_type='application/webhook+json',
                               HTTP_AUTHORIZATION=signed(body))
        self.assertEqual(res.status_code, 401)
        self.live.refresh_from_db()
        self.assertEqual(self.live.status, 'live')


@override_settings(R2_ACCOUNT_ID='acc', R2_ACCESS_KEY_ID='k', R2_SECRET_ACCESS_KEY='s', R2_BUCKET='b')
class RecordingTest(LiveBase):

    def test_starting_records_into_r2_and_ending_stops_it(self):
        with mock.patch('apps.liveclass.livekit._api', return_value={'egress_id': 'EG_1'}) as api:
            self.post(self.tutor, 'start')
            self.post(self.tutor, 'end')
        start, stop = api.call_args_list
        self.assertEqual(start.args[0], 'StartRoomCompositeEgress')
        output = start.args[1]['file_outputs'][0]
        self.assertEqual((output['filepath'], output['s3']['bucket']), (f'liveclass/{self.live.room}.mp4', 'b'))
        self.assertEqual(stop.args, ('StopEgress', {'egress_id': 'EG_1'}))

    def test_a_failed_recording_does_not_stop_the_class(self):
        with mock.patch('apps.liveclass.livekit._api', side_effect=OSError('down')):
            self.assertEqual(self.post(self.tutor, 'start').status_code, 200)

    def test_only_the_batch_gets_a_link_to_watch(self):
        self.live.recording_key = 'liveclass/x.mp4'
        self.live.save()
        with mock.patch('apps.liveclass.livekit.recording_link', return_value='https://r2/signed'):
            self.assertEqual(self.as_(self.student).get(f'/api/liveclass/classes/{self.live.pk}/recording/').json(),
                             {'url': 'https://r2/signed'})
            self.assertEqual(self.as_(self.outsider).get(f'/api/liveclass/classes/{self.live.pk}/recording/').status_code, 404)
