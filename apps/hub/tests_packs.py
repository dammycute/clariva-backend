"""Hub Lite exam packs: what goes in (never answer keys), the lock, versions, payment, pictures, and the hub's sync."""
import base64
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.classes.models import Class
from apps.exams.models import Exam, ExamSession, Question, Subject
from apps.schools.models import School
from apps.students.models import StudentProfile

from .models import ExamPack, HubIdentity, HubPack, OfflineBatch
from .packs import PackError, build_manifest, current_pack, fetch_pictures, locked_pack, open_pack
from .signing import sign_headers
from .sync import sync_packs
from .tests import HubTestBase, meta

SECRET_ANSWER = 'Jupiter-is-the-answer'
SECRET_EXPLANATION = 'Because-it-is-the-biggest'


class PackBase(HubTestBase):
    def setUp(self):
        super().setUp()
        self.cls = Class.objects.create(school=self.school, name='SS2A', year_group='SS2', arm='A')
        self.cls_b = Class.objects.create(school=self.school, name='SS1A', year_group='SS1', arm='A')
        self.stu = self._student('stu1', self.cls, 'Q001')
        self.not_in_class = self._student('stu2', self.cls_b, 'Q002')
        self.left = self._student('stu3', self.cls, 'Q003', status='graduated')
        subject = Subject.objects.create(school=self.school, name='Science', year_group='SS2')
        self.exam = Exam.objects.create(school=self.school, title='Science test', subject=subject, duration_mins=30,
                                        status='published', end_time=timezone.now() + timedelta(days=2))
        self.exam.classes.add(self.cls)
        OfflineBatch.objects.create(school=self.school, term='', academic_year='', component='')
        self.q =Question.objects.create(school=self.school, exam=self.exam, body='Largest planet?', question_type='short_answer',
                                         correct_answer=SECRET_ANSWER, accepted_answers=[SECRET_ANSWER + '-too'],
                                         explanation=SECRET_EXPLANATION, mark=2)
        res, self.private = self.pair(self.make_hub()['pairing_code'])
        self.hub_id = res.data['hub_id']

    def _student(self, username, cls, adm, status='active'):
        user = self._user(username, 'student', self.school)
        StudentProfile.objects.create(school=self.school, user=user, admission_no=adm, class_group=cls,
                                      student_status=status)
        return user

    def hub_get(self, path):
        return APIClient().get(path, **meta(sign_headers(self.hub_id, self.private, 'GET', path, b'')))


class ManifestTest(PackBase):

    def test_no_answer_key_or_explanation_anywhere(self):
        text = json.dumps(build_manifest(self.exam))
        self.assertNotIn(SECRET_ANSWER, text)
        self.assertNotIn(SECRET_EXPLANATION, text)
        self.assertNotIn('correct_answer', text)
        self.assertNotIn('accepted_answers', text)
        self.assertIn('Largest planet?', text)

    def test_only_students_who_may_sit_it(self):
        students = build_manifest(self.exam)['students']
        self.assertEqual([s['admission_no'] for s in students], ['Q001'])
        self.assertEqual(set(students[0]), {'id', 'first_name', 'last_name', 'admission_no', 'class', 'password_hash', 'pin_hash'})

    def test_same_content_same_version_and_a_change_makes_a_new_one(self):
        first, _ = current_pack(self.exam)
        again, _ = current_pack(self.exam)
        self.assertEqual(first.pk, again.pk)
        self.q.body = 'Largest planet in the solar system?'
        self.q.save()
        second, _ = current_pack(self.exam)
        self.assertEqual(second.version, 2)
        self.assertNotEqual(first.key, second.key)

    def test_the_answer_key_changing_does_not_make_a_new_version(self):
        first, _ = current_pack(self.exam)
        Question.objects.filter(pk=self.q.pk).update(correct_answer='Saturn')
        self.assertEqual(current_pack(self.exam)[0].pk, first.pk)


class LockTest(PackBase):

    def test_locked_pack_opens_only_with_its_key_and_hides_the_questions(self):
        pack, manifest = current_pack(self.exam)
        sent = locked_pack(pack, manifest)
        raw = base64.b64decode(sent['ciphertext'])
        self.assertNotIn(b'Largest planet', raw)
        self.assertNotIn('Largest planet', json.dumps(sent))
        body = open_pack(pack.key, sent['exam_id'], sent['version'], sent['nonce'], sent['ciphertext'])
        self.assertEqual(body['questions'][0]['body'], 'Largest planet?')
        self.assertEqual(body['version'], 1)

    def test_wrong_key_changed_file_or_other_version_is_refused(self):
        pack, manifest = current_pack(self.exam)
        sent = locked_pack(pack, manifest)
        other_key = base64.b64encode(b'k' * 32).decode()
        with self.assertRaises(PackError):
            open_pack(other_key, sent['exam_id'], 1, sent['nonce'], sent['ciphertext'])
        tampered = bytearray(base64.b64decode(sent['ciphertext']))
        tampered[5] ^= 1
        with self.assertRaises(PackError):
            open_pack(pack.key, sent['exam_id'], 1, sent['nonce'], base64.b64encode(bytes(tampered)).decode())
        with self.assertRaises(PackError):
            open_pack(pack.key, sent['exam_id'], 2, sent['nonce'], sent['ciphertext'])

    def test_the_key_is_stored_encrypted(self):
        pack, _ = current_pack(self.exam)
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute('SELECT key FROM hub_exampack WHERE id = %s', [pack.pk.hex])
            stored = cur.fetchone()[0]
        self.assertNotIn(pack.key, str(stored))


class PictureTest(PackBase):

    def test_internal_addresses_are_never_fetched(self):
        for url in ('http://127.0.0.1/x.png', 'http://169.254.169.254/latest/meta-data', 'http://10.0.0.5/a.png',
                    'file:///etc/passwd'):
            with self.subTest(url=url), mock.patch('apps.hub.packs.requests.get') as get:
                with self.assertRaises(PackError):
                    fetch_pictures({'questions': [{'image_url': url}]})
                get.assert_not_called()

    def test_site_pictures_are_left_for_the_hub_pages(self):
        self.assertEqual(fetch_pictures({'questions': [{'image_url': '/practice/figures/a.png'}]}), {})

    def test_public_pictures_are_packed(self):
        response = mock.Mock(status_code=200, is_redirect=False, headers={'Content-Type': 'image/png'})
        response.raw.read.return_value = b'PNGDATA'
        with mock.patch('apps.hub.packs._public_address', return_value=True), \
                mock.patch('apps.hub.packs.requests.get', return_value=response) as get:
            pics = fetch_pictures({'questions': [{'image_url': 'https://img.example.com/a.png'}]})
        self.assertEqual(base64.b64decode(pics['https://img.example.com/a.png']['data']), b'PNGDATA')
        self.assertFalse(get.call_args.kwargs['allow_redirects'])


class EndpointTest(PackBase):

    def test_list_shows_only_this_schools_open_published_exams(self):
        Exam.objects.create(school=self.school, title='Draft', duration_mins=10, status='draft')
        Exam.objects.create(school=self.school, title='Over', duration_mins=10, status='published',
                            end_time=timezone.now() - timedelta(hours=1))
        Exam.objects.create(school=self.other, title='Kings exam', duration_mins=10, status='published')
        res = self.hub_get('/api/hub/packs/')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual([p['title'] for p in res.data['packs']], ['Science test'])
        self.assertNotIn('Largest planet', json.dumps(res.data))

    def test_download_is_locked_and_for_own_school_only(self):
        res = self.hub_get(f'/api/hub/packs/{self.exam.id}/')
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('Largest planet', json.dumps(res.data))
        self.assertNotIn('key', res.data)
        other = Exam.objects.create(school=self.other, title='Kings exam', duration_mins=10, status='published')
        self.assertEqual(self.hub_get(f'/api/hub/packs/{other.id}/').status_code, 404)

    def test_people_cannot_download_packs(self):
        self.assertEqual(self.as_user(self.admin).get(f'/api/hub/packs/{self.exam.id}/').status_code, 403)
        self.assertEqual(self.as_user(self.stu).get('/api/hub/packs/').status_code, 403)

    @override_settings(BILLING_ENFORCE=True)
    def test_an_unpaid_school_gets_no_packs(self):
        from django.core.cache import cache
        cache.clear()
        School.objects.filter(pk=self.school.pk).update(access_until=None)
        res = self.hub_get('/api/hub/packs/')
        self.assertEqual(res.status_code, 402)
        self.assertEqual(self.hub_get(f'/api/hub/packs/{self.exam.id}/').status_code, 402)
        cache.clear()
        School.objects.filter(pk=self.school.pk).update(access_until=timezone.localdate() + timedelta(days=60))
        self.assertEqual(self.hub_get('/api/hub/packs/').status_code, 200)

    def test_a_bad_picture_gives_a_plain_message(self):
        Question.objects.create(school=self.school, exam=self.exam, body='Look', question_type='mcq',
                                options=['a', 'b'], correct_answer='A', image_url='http://127.0.0.1/x.png')
        res = self.hub_get(f'/api/hub/packs/{self.exam.id}/')
        self.assertEqual(res.status_code, 502)
        self.assertIn('public web address', res.data['detail'])


@override_settings(HUB_MODE=True)
class SyncTest(PackBase):
    """The hub's sync, talking to the real endpoints (both sides share the test database)."""

    def setUp(self):
        super().setUp()
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')

        def fake_call(method, path, payload=None):
            res = self.hub_get(path)
            self.assertEqual(res.status_code, 200, res.content)
            return res.data
        patcher = mock.patch('apps.hub.sync.call', side_effect=fake_call)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_downloads_once_then_only_changes(self):
        report = sync_packs()
        self.assertEqual(report.downloaded, ['Science test'])
        stored = HubPack.objects.get()
        self.assertNotIn('Largest planet', stored.ciphertext)
        self.assertEqual(sync_packs().unchanged, ['Science test'])
        self.q.body = 'Changed'
        self.q.save()
        self.assertEqual(sync_packs().downloaded, ['Science test'])
        self.assertEqual(HubPack.objects.get().version, 2)
        key = ExamPack.objects.get(exam=self.exam, version=2).key
        body = open_pack(key, str(self.exam.id), 2, HubPack.objects.get().nonce, HubPack.objects.get().ciphertext)
        self.assertEqual(body['questions'][0]['body'], 'Changed')

    def test_a_started_exam_keeps_its_version(self):
        sync_packs()
        ExamSession.objects.create(exam=self.exam, student=self.stu, school=self.school)
        self.q.body = 'Changed after the start'
        self.q.save()
        report = sync_packs()
        self.assertEqual(report.kept_frozen, ['Science test'])
        self.assertEqual(HubPack.objects.get().version, 1)

    def test_an_exam_taken_down_is_removed_unless_started(self):
        sync_packs()
        Exam.objects.filter(pk=self.exam.pk).update(status='draft')
        self.assertEqual(sync_packs().removed, ['Science test'])
        self.assertFalse(HubPack.objects.exists())

    def test_a_pack_for_a_newer_hub_app_is_not_downloaded(self):
        with mock.patch('apps.hub.sync.ENGINE_VERSION', 0):
            report = sync_packs()
        self.assertEqual(report.downloaded, [])
        self.assertIn('newer hub app', report.problems[0])
