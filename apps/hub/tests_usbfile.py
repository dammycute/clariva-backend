"""Hub Lite Phase 2, milestone 3: the USB results file."""
import json
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import ExamAnswer, ExamSession

from .models import Hub, HubIdentity, HubPack, HubResult
from .tests_packs import SECRET_ANSWER
from .tests_results import ResultsBase
from .usbfile import FileError, make_file, open_file, results_key


class UsbFileBase(ResultsBase):
    """Cloud and hub share the test database, as in the other hub tests. The hub's attempt is written, the file
    is made, then the attempt is removed again, so Clarriva sees the file as if it came from a separate laptop."""

    def setUp(self):
        super().setUp()
        self.hub = Hub.objects.get(pk=self.hub_id)
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens',
                                   results_public_key=results_key(self.hub))
        HubPack.objects.create(exam_id=self.exam.id, version=2, content_hash='x', title=self.exam.title,
                               duration_mins=30, nonce='n', ciphertext='c', unlocked_at=timezone.now())

    def hub_file(self, answer=SECRET_ANSWER):
        session = ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu,
                                             status='submitted', started_at=timezone.now(),
                                             submitted_at=timezone.now())
        ExamAnswer.objects.create(session=session, question=self.q, answer=answer)
        with override_settings(HUB_MODE=True):
            name, text, attempts = make_file()
        session_id = session.pk
        session.delete()                                   # gone from "the laptop"; Clarriva has not seen it
        return name, text, attempts, session_id

    def upload(self, text, user=None):
        return self.as_user(user or self.admin).post('/api/hub/results-file/', {'file': text}, format='json')


class UsbFileTest(UsbFileBase):

    def test_the_file_is_locked_and_signed(self):
        name, text, attempts, _ = self.hub_file()
        self.assertTrue(name.startswith('clarriva-results-') and name.endswith('.json'))
        self.assertEqual(attempts, 1)
        header = json.loads(text)
        self.assertEqual((header['format'], header['attempts'], header['school']), ('clarriva-hub-results', 1, 'Queens'))
        self.assertNotIn(SECRET_ANSWER, text)
        self.assertNotIn(str(self.stu.pk), text)
        self.assertTrue(header['signature'])

    def test_an_admin_uploads_it_and_the_results_are_marked(self):
        _, text, _, session_id = self.hub_file()
        res = self.upload(text)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data['hub'], res.data['saved'], res.data['already_there'], res.data['refused']),
                         (self.hub.name, 1, 0, []))
        session = ExamSession.objects.get(pk=session_id)
        self.assertEqual((session.score, session.total_marks), (2, 2))
        self.assertEqual(HubResult.objects.get().via, 'file')

    def test_uploading_again_or_after_a_sync_changes_nothing(self):
        _, text, _, _ = self.hub_file()
        self.upload(text)
        res = self.upload(text)
        self.assertEqual((res.data['saved'], res.data['already_there']), (0, 1))
        self.assertEqual(ExamSession.objects.count(), 1)

    def test_a_changed_file_is_refused(self):
        _, text, _, _ = self.hub_file()
        header = json.loads(text)
        header['attempts'] = 0
        res = self.upload(json.dumps(header))
        self.assertEqual(res.status_code, 400)
        self.assertIn('changed after the hub made it', res.data['detail'])
        self.assertFalse(ExamSession.objects.exists())

    def test_a_file_signed_by_another_key_is_refused(self):
        from .signing import new_key_pair
        _, text, _, _ = self.hub_file()
        other_private, _ = new_key_pair()
        HubIdentity.objects.update(private_key=other_private)
        _, forged, _, _ = self.hub_file()
        self.assertEqual(self.upload(forged).status_code, 400)

    def test_only_the_schools_admins_and_only_its_own_hubs(self):
        _, text, _, _ = self.hub_file()
        self.assertEqual(self.upload(text, self.teacher).status_code, 403)
        res = self.upload(text, self.other_admin)
        self.assertEqual(res.status_code, 400)
        self.assertIn('not one of this school', res.data['detail'])
        self.assertFalse(ExamSession.objects.exists())

    def test_rubbish_is_refused_plainly(self):
        for junk in ('', 'hello', json.dumps({'format': 'something'}), json.dumps([1, 2])):
            res = self.upload(junk)
            self.assertEqual(res.status_code, 400, junk)
            self.assertIn('not a results file', res.data['detail'])

    def test_a_switched_off_hubs_file_still_counts(self):
        _, text, _, _ = self.hub_file()
        Hub.objects.filter(pk=self.hub_id).update(revoked_at=timezone.now())
        self.assertEqual(self.upload(text).data['saved'], 1)

    def test_open_file_needs_the_private_key(self):
        _, text, _, _ = self.hub_file()
        Hub.objects.filter(pk=self.hub_id).update(results_public_key='', results_private_key='')
        with self.assertRaisesMessage(FileError, 'no longer has'):
            open_file(text, self.school)


@override_settings(HUB_MODE=True)
class HubSideFileTest(UsbFileBase):

    def test_the_hub_needs_its_results_key_first(self):
        HubIdentity.objects.update(results_public_key='')
        with self.assertRaisesMessage(FileError, 'Sync once while online'):
            make_file()

    def test_save_button_gives_the_file(self):
        ExamSession.objects.create(school=self.school, exam=self.exam, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())
        res = APIClient().post('/api/hub/local/results-file/')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['attempts'], 1)
        self.assertEqual(json.loads(res.data['content'])['format'], 'clarriva-hub-results')

    def test_a_hub_learns_its_key_from_a_sync(self):
        from .outbox import send_results
        HubIdentity.objects.update(results_public_key='')
        with mock.patch('apps.hub.outbox.call', return_value={'results_key': 'KEY', 'results': []}) as call:
            send_results()
        call.assert_called_once_with('GET', '/api/hub/whoami/')
        self.assertEqual(HubIdentity.objects.get().results_public_key, 'KEY')

    def test_pairing_gives_the_key(self):
        res, _ = self.pair(self.make_hub()['pairing_code'])
        self.assertTrue(res.data['results_key'])
