"""Hub Lite milestone 3: offline batches, exam PINs and slips, and signing in on the hub with a PIN."""
from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.exams.models import Exam
from apps.students.models import StudentProfile

from .local import import_roster, pin_sign_in
from .models import ExamPin, HubIdentity, HubPack, HubPin, OfflineBatch
from .packs import build_manifest, exams_for_hub
from .pins import is_offline
from .tests_packs import PackBase


class BatchTest(PackBase):

    def setUp(self):
        super().setUp()
        OfflineBatch.objects.all().delete()
        self.exam.term, self.exam.academic_year, self.exam.component = '1st Term', '2026/2027', 'exam'
        self.exam.save()
        self.online_test = Exam.objects.create(school=self.school, title='Test 1', duration_mins=20, status='published',
                                               term='1st Term', academic_year='2026/2027', component='ca1')
        self.online_test.classes.add(self.cls)

    def add_batch(self, user=None, **data):
        body = {'term': '1st Term', 'academic_year': '2026/2027', 'component': 'exam', **data}
        return self.as_user(user or self.admin).post('/api/hub/batches/', body, format='json')

    def test_a_batch_is_all_offline_and_nothing_else_goes(self):
        self.assertEqual(list(exams_for_hub(self.school)), [])
        self.assertEqual(self.add_batch().status_code, 201)
        self.assertEqual([e.title for e in exams_for_hub(self.school)], ['Science test'])
        self.assertTrue(is_offline(self.exam))
        self.assertFalse(is_offline(self.online_test))

    def test_offline_exams_cannot_be_started_online(self):
        self.add_batch()
        student = self.as_user(self.stu)
        res = student.post(f'/api/exams/exams/{self.exam.id}/start/')
        self.assertEqual(res.status_code, 403)
        self.assertIn('exam hub', res.data['error'])
        self.assertEqual(student.post(f'/api/exams/exams/{self.online_test.id}/start/').status_code, 200)

    def test_removing_the_batch_brings_the_exams_back_online(self):
        batch = self.add_batch().data
        self.assertEqual(self.as_user(self.admin).delete(f'/api/hub/batches/{batch["id"]}/').status_code, 204)
        self.assertFalse(is_offline(self.exam))
        self.assertEqual(self.as_user(self.stu).post(f'/api/exams/exams/{self.exam.id}/start/').status_code, 200)

    def test_exams_with_no_part_are_their_own_batch(self):
        Exam.objects.filter(pk=self.exam.pk).update(component=None)
        self.add_batch(component='')
        self.exam.refresh_from_db()
        self.assertTrue(is_offline(self.exam))
        self.assertFalse(is_offline(self.online_test))

    def test_only_admins_and_no_duplicates_or_odd_parts(self):
        self.assertEqual(self.add_batch(user=self.teacher).status_code, 403)
        self.assertEqual(self.add_batch().status_code, 201)
        self.assertEqual(self.add_batch().status_code, 400)
        self.assertEqual(self.add_batch(component='anything').status_code, 400)
        self.assertEqual(self.as_user(self.other_admin).get('/api/hub/batches/').data['results'], [])


class SlipsTest(PackBase):

    def url(self, exam=None):
        return f'/api/hub/exams/{(exam or self.exam).id}/slips/'

    def test_pins_are_made_once_shown_once_and_kept_hashed(self):
        res = self.as_user(self.admin).post(self.url(), {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.data['slips']), 1)
        slip = res.data['slips'][0]
        self.assertRegex(slip['pin'], r'^\d{6}$')
        self.assertEqual(slip['admission_no'], 'Q001')
        stored = ExamPin.objects.get(exam=self.exam, student=self.stu)
        self.assertNotIn(slip['pin'], stored.pin_hash)
        self.assertTrue(check_password(slip['pin'], stored.pin_hash))
        again = self.as_user(self.admin).post(self.url(), {}, format='json')
        self.assertEqual(again.data['slips'], [])
        status = self.as_user(self.admin).get(self.url()).data
        self.assertEqual((status['offline'], status['students'], status['with_pin']), (True, 1, 1))

    def test_replacing_gives_new_pins_and_a_new_pack(self):
        first = self.as_user(self.admin).post(self.url(), {}, format='json').data['slips'][0]['pin']
        before = build_manifest(self.exam)
        new = self.as_user(self.admin).post(self.url(), {'replace': True}, format='json').data['slips'][0]['pin']
        stored = ExamPin.objects.get(exam=self.exam, student=self.stu).pin_hash
        self.assertTrue(check_password(new, stored))
        if new != first:
            self.assertFalse(check_password(first, stored))
        self.assertNotEqual(before['students'][0]['pin_hash'], build_manifest(self.exam)['students'][0]['pin_hash'])

    def test_pin_hash_goes_in_the_pack(self):
        self.as_user(self.admin).post(self.url(), {}, format='json')
        row = build_manifest(self.exam)['students'][0]
        self.assertEqual(row['pin_hash'], ExamPin.objects.get(student=self.stu).pin_hash)

    def test_only_admins_of_the_school_and_only_offline_exams(self):
        self.assertEqual(self.as_user(self.teacher).post(self.url(), {}).status_code, 403)
        self.assertEqual(self.as_user(self.stu).get(self.url()).status_code, 403)
        self.assertEqual(self.as_user(self.other_admin).get(self.url()).status_code, 404)
        OfflineBatch.objects.all().delete()
        res = self.as_user(self.admin).post(self.url(), {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertFalse(ExamPin.objects.exists())


@override_settings(HUB_MODE=True)
class HubSignInTest(PackBase):
    """The hub side, with the pack opened as milestone 4 will do it."""

    def setUp(self):
        super().setUp()
        self.pin = self.as_user(self.admin).post(f'/api/hub/exams/{self.exam.id}/slips/', {}, format='json').data['slips'][0]['pin']
        HubIdentity.objects.create(hub_id=self.hub_id, cloud_url='http://cloud', private_key=self.private,
                                   school_id=self.school.pk, school_name='Queens')
        HubPack.objects.create(exam_id=self.exam.id, version=1, content_hash='x', title=self.exam.title,
                               duration_mins=30, end_time=self.exam.end_time, nonce='n', ciphertext='c')
        self.assertEqual(import_roster(build_manifest(self.exam)), 1)

    def login(self, number, pin):
        return APIClient().post('/api/auth/student-login/', {'student_id': number, 'password': pin}, format='json')

    def test_right_number_and_pin_signs_in_for_that_exam(self):
        res = self.login('q001', self.pin)
        self.assertEqual(res.status_code, 200, res.content)
        from rest_framework_simplejwt.tokens import AccessToken
        self.assertEqual(AccessToken(res.data['access'])['hub_exam'], str(self.exam.id))

    def test_an_old_token_in_the_browser_does_not_block_sign_in(self):
        from rest_framework_simplejwt.tokens import AccessToken
        gone = AccessToken()
        gone['user_id'] = '00000000-0000-0000-0000-000000000000'
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {gone}')
        res = client.post('/api/auth/student-login/', {'student_id': 'q001', 'password': self.pin}, format='json')
        self.assertEqual(res.status_code, 200, res.content)

    def test_wrong_pin_or_number_gets_the_same_answer(self):
        wrong_pin = self.login('Q001', '000000' if self.pin != '000000' else '111111')
        wrong_number = self.login('NOPE', self.pin)
        self.assertEqual(wrong_pin.status_code, 400)
        self.assertEqual(wrong_pin.data, wrong_number.data)

    def test_the_normal_password_does_not_work_on_the_hub(self):
        self.stu.set_password('pass1234')
        self.stu.save()
        self.assertEqual(self.login('Q001', 'pass1234').status_code, 400)

    def test_no_sign_in_after_the_exam_is_over(self):
        HubPack.objects.update(end_time=timezone.now() - timedelta(minutes=1))
        self.assertIsNone(pin_sign_in('Q001', self.pin))

    def test_no_sign_in_before_the_pack_is_opened(self):
        HubPin.objects.all().delete()
        self.assertEqual(self.login('Q001', self.pin).status_code, 400)

    def test_import_keeps_cloud_ids_and_drops_removed_pins(self):
        self.assertTrue(StudentProfile.objects.filter(user_id=self.stu.pk, admission_no='Q001').exists())
        ExamPin.objects.all().delete()
        import_roster(build_manifest(self.exam))
        self.assertFalse(HubPin.objects.exists())

    @override_settings(HUB_MODE=False)
    def test_online_sign_in_ignores_pins(self):
        self.assertEqual(self.login('Q001', self.pin).status_code, 400)
