"""Follow-ups to extend time / close exam (written test-first):
1. Clarriva warns the school admin when time was extended or an exam was closed with students still writing.
2. A Clarriva admin can reopen a closed exam; the hub picks it up at its next sync.
3. The hub health page counts only students still writing.
"""
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from apps.exams.models import Exam, ExamSession

from .chain import entries, receive_log, record
from .models import Hub, HubExamReopen, HubLogEntry, HubPack
from .sync import sync_packs
from .tests_results import ResultsBase
from .tests_room_tools import RoomToolsBase


class AdminWarningsTest(ResultsBase):

    def setUp(self):
        super().setUp()
        self.hub = Hub.objects.get(pk=self.hub_id)

    def flags(self, user=None):
        res = self.as_user(user or self.admin).get(f'/api/hub/exams/{self.exam.id}/flags/')
        self.assertEqual(res.status_code, 200, res.content)
        return {f['kind']: f for f in res.data['flags']}

    def hub_writes(self, *calls):
        with override_settings(HUB_MODE=True):
            for kind, detail, student in calls:
                record(kind, exam_id=self.exam.id, student_id=student, **detail)
        receive_log(self.hub, entries())

    def test_extra_time_is_listed_with_who_how_much_and_why(self):
        self.hub_writes(('time_extended', {'minutes': 10, 'reason': 'Power cut at 9:10', 'whole_room': True,
                                           'students': 12}, None),
                        ('time_extended', {'minutes': 5, 'reason': 'Laptop restarted', 'whole_room': False,
                                           'students': 1}, self.stu.pk))
        text = self.flags()['time_extended']['text']
        self.assertIn('10 minutes for everyone', text)
        self.assertIn('Power cut at 9:10', text)
        self.assertIn('5 minutes for ' + (self.stu.get_full_name() or self.stu.username), text)
        self.assertIn('Laptop restarted', text)

    def test_a_close_with_students_still_writing_is_listed_and_can_be_reopened(self):
        self.hub_writes(('exam_closed', {'submitted': 7}, None))
        flag = self.flags()['closed_early']
        self.assertIn('7', flag['text'])
        self.assertEqual(flag['can_reopen'], True)

    def test_a_close_with_nobody_writing_is_not_a_warning(self):
        self.hub_writes(('exam_closed', {'submitted': 0}, None))
        self.assertNotIn('closed_early', self.flags())

    def test_a_long_reason_is_cut_in_the_warning(self):
        self.hub_writes(('time_extended', {'minutes': 5, 'reason': 'x' * 1500, 'whole_room': True, 'students': 1}, None))
        self.assertLess(len(self.flags()['time_extended']['text']), 400)

    def test_entries_from_another_schools_hub_are_ignored(self):
        spy = Hub.objects.create(school=self.other, name='Spy hub')
        with override_settings(HUB_MODE=True):
            record('exam_closed', exam_id=self.exam.id, submitted=9)
            record('time_extended', exam_id=self.exam.id, minutes=15, reason='Forged', whole_room=True, students=1)
        receive_log(spy, entries())
        self.assertEqual(self.flags(), {})

    def test_an_exam_with_no_such_entries_has_neither_warning(self):
        self.assertEqual(set(self.flags()), set())


class ReopenTest(ResultsBase):

    def setUp(self):
        super().setUp()
        self.hub = Hub.objects.get(pk=self.hub_id)

    def reopen(self, user=None):
        return self.as_user(user or self.admin).post(f'/api/hub/exams/{self.exam.id}/reopen/', {}, format='json')

    def closed_on_hub(self):
        with override_settings(HUB_MODE=True):
            record('exam_closed', exam_id=self.exam.id, submitted=3)
        receive_log(self.hub, entries())

    def test_only_a_school_admin_may_reopen(self):
        self.closed_on_hub()
        self.assertEqual(self.reopen(self.teacher).status_code, 403)
        self.assertEqual(self.reopen(self.other_admin).status_code, 404)        # another school's exam
        self.assertEqual(HubExamReopen.objects.count(), 0)

    def test_an_exam_the_hub_never_closed_cannot_be_reopened(self):
        self.assertEqual(self.reopen().status_code, 409)

    def test_another_schools_hub_cannot_make_an_exam_reopenable(self):
        spy = Hub.objects.create(school=self.other, name='Spy hub')
        with override_settings(HUB_MODE=True):
            record('exam_closed', exam_id=self.exam.id, submitted=1)
        receive_log(spy, entries())
        self.assertEqual(self.reopen().status_code, 409)

    def test_a_reopen_is_kept_with_who_asked_and_shown_to_the_hub_as_a_count(self):
        self.closed_on_hub()
        self.assertEqual(self.reopen().status_code, 200)
        row = HubExamReopen.objects.get()
        self.assertEqual((row.exam_id, row.requested_by_id), (self.exam.id, self.admin.pk))
        listing = APIClientHub(self).get('/api/hub/packs/').data['packs']
        self.assertEqual(listing[0]['reopened'], 1)

    def test_asking_twice_for_the_same_close_is_refused(self):
        self.closed_on_hub()
        self.reopen()
        self.assertEqual(self.reopen().status_code, 409)
        self.assertEqual(HubExamReopen.objects.count(), 1)

    def test_the_warning_stops_offering_reopen_once_it_is_asked_for(self):
        self.closed_on_hub()
        self.reopen()
        flags = {f['kind']: f for f in self.as_user(self.admin).get(f'/api/hub/exams/{self.exam.id}/flags/').data['flags']}
        self.assertEqual(flags['closed_early']['can_reopen'], False)
        self.assertIn('reopen', flags['closed_early']['text'].lower())

    def test_a_second_close_after_a_reopen_can_be_reopened_again(self):
        self.closed_on_hub()
        self.reopen()
        self.closed_on_hub()
        self.assertEqual(self.reopen().status_code, 200)
        self.assertEqual(HubExamReopen.objects.count(), 2)


def APIClientHub(case):
    """A signed call from the paired hub, to the cloud (the tests share one database)."""
    class _Client:
        def get(self, path):
            return case.hub_get(path)
    return _Client()


class HubAppliesReopenTest(RoomToolsBase):

    def listing(self, reopened):
        pack = HubPack.objects.get(exam_id=self.exam_id)
        return {'packs': [{'exam_id': str(self.exam_id), 'title': pack.title, 'version': pack.version,
                           'content_hash': pack.content_hash, 'min_engine': pack.min_engine,
                           'start_time': None, 'end_time': None, 'reopened': reopened}],
                'server_time': timezone.now().isoformat()}

    def sync(self, reopened):
        with mock.patch('apps.hub.sync.call', return_value=self.listing(reopened)):
            return sync_packs()

    def test_a_reopen_from_clarriva_makes_a_closed_exam_open_again_and_is_logged(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'closed')
        self.sync(reopened=1)
        exam = Exam.objects.get(pk=self.exam_id)
        self.assertEqual((exam.status, exam.closed_at), ('published', None))
        self.assertEqual(HubLogEntry.objects.filter(kind='exam_reopened').count(), 1)
        self.assertEqual(HubPack.objects.get(exam_id=self.exam_id).reopened, 1)

    def test_students_handed_in_by_the_close_stay_handed_in(self):
        token, _, session = self.start_writing()
        self.local('close/', {'pass': token})
        self.sync(reopened=1)
        self.assertEqual(ExamSession.objects.get(pk=session.pk).status, 'submitted')

    def test_the_same_reopen_is_not_applied_twice(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        self.sync(reopened=1)
        self.local('close/', {'pass': token})                      # closed again by the teacher
        self.sync(reopened=1)                                      # Clarriva still says 1
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'closed')
        self.assertEqual(HubLogEntry.objects.filter(kind='exam_reopened').count(), 1)

    def test_an_old_cloud_without_the_number_changes_nothing(self):
        token, _, _ = self.start_writing()
        self.local('close/', {'pass': token})
        listing = self.listing(0)
        del listing['packs'][0]['reopened']
        with mock.patch('apps.hub.sync.call', return_value=listing):
            sync_packs()
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'closed')

    def test_a_reopen_for_an_exam_that_is_not_closed_only_remembers_the_number(self):
        self.get_pass()
        self.sync(reopened=2)
        self.assertEqual(HubPack.objects.get(exam_id=self.exam_id).reopened, 2)
        self.assertEqual(Exam.objects.get(pk=self.exam_id).status, 'published')
        self.assertEqual(HubLogEntry.objects.filter(kind='exam_reopened').count(), 0)

    def test_after_a_reopen_students_can_start_again(self):
        token = self.get_pass()
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(minutes=1))
        client = self.sign_in()
        self.local('close/', {'pass': token})
        self.assertEqual(client.post(f'/api/exams/exams/{self.exam_id}/start/').status_code, 403)
        self.sync(reopened=1)
        self.assertEqual(client.post(f'/api/exams/exams/{self.exam_id}/start/').status_code, 200)


class DevicesCountTest(RoomToolsBase):

    def devices(self):
        from rest_framework.test import APIClient
        res = APIClient().get('/api/hub/local/health/', REMOTE_ADDR='127.0.0.1')
        return {i['key']: i for i in res.data['items']}['devices']['value']

    def test_only_students_still_writing_are_counted(self):
        token, client, session = self.start_writing()
        self.assertEqual(self.devices(), '1 writing now')
        client.post(f'/api/exams/sessions/{session.pk}/submit/', {'answers': {}}, format='json')
        self.assertEqual(self.devices(), '0 writing now')

    def test_a_student_who_only_signed_in_is_not_counted(self):
        self.get_pass()
        self.sign_in()
        self.assertEqual(self.devices(), '0 writing now')
