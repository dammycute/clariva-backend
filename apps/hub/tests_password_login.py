"""Students sign in on the hub with their admission number and normal password; the hub PIN is the backup."""
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .invigilate import give_new_pin, room
from .local import hub_sign_in, import_pack, purge_old_logins
from .models import HubPack, HubPin, TermPin
from .packs import build_manifest
from .results import was_expected
from .tests_packs import PackBase
from .tests_unlock import OpenExamBase

PASSWORD = 'mango7river'


class PackCarriesPasswordsTest(PackBase):

    def row(self):
        return build_manifest(self.exam)['students'][0]

    def test_the_stored_hash_goes_in_the_pack_never_the_password(self):
        self.stu.set_password(PASSWORD)
        self.stu.save()
        self.assertEqual(self.row()['password_hash'], self.stu.password)
        self.assertNotIn(PASSWORD, str(build_manifest(self.exam)))

    def test_a_changed_password_makes_a_new_pack(self):
        from .packs import current_pack
        self.stu.set_password(PASSWORD)
        self.stu.save()
        first = current_pack(self.exam)[0].version
        self.assertEqual(current_pack(self.exam)[0].version, first)
        self.stu.set_password('another9one')
        self.stu.save()
        self.assertEqual(current_pack(self.exam)[0].version, first + 1)

    def test_a_student_with_no_password_sends_nothing(self):
        self.stu.set_unusable_password()
        self.stu.save()
        self.assertEqual(self.row()['password_hash'], '')

    def test_results_need_an_eligible_student_or_a_slip(self):
        self.assertTrue(was_expected(self.exam, self.stu.pk))
        self.assertFalse(was_expected(self.exam, self.not_in_class.pk))
        self.assertFalse(was_expected(self.exam, self.teacher.pk))
        TermPin.objects.create(school=self.school, term='', academic_year='', student=self.not_in_class, pin_hash='x')
        self.assertTrue(was_expected(self.exam, self.not_in_class.pk))


@override_settings(HUB_MODE=True)
class PasswordSignInTest(OpenExamBase):

    def setUp(self):
        super().setUp()
        self.stu.set_password(PASSWORD)
        self.stu.save()
        import_pack({**build_manifest(self.exam), 'pictures': {}})
        HubPack.objects.update(unlocked_at=timezone.now())

    def login(self, secret, number='q001'):
        return APIClient().post('/api/auth/student-login/', {'student_id': number, 'password': secret}, format='json')

    def test_admission_number_and_password_sign_in_for_the_exam(self):
        res = self.login(PASSWORD)
        self.assertEqual(res.status_code, 200, res.content)
        from rest_framework_simplejwt.tokens import AccessToken
        self.assertEqual(AccessToken(res.data['access'])['hub_exam'], str(self.exam_id))

    def test_the_pin_still_works_as_the_backup(self):
        self.assertEqual(self.login(self.pin).status_code, 200)

    def test_wrong_password_and_wrong_number_get_the_same_answer(self):
        wrong = self.login('mango7rivet')
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(wrong.data, self.login(PASSWORD, 'NOPE').data)

    def test_the_hash_is_kept_apart_from_the_hub_account(self):
        from apps.accounts.models import User
        hub_row = HubPin.objects.get(exam_id=self.exam_id)
        self.assertEqual(hub_row.password_hash, User.objects.get(pk=self.stu.pk).password)

    def test_a_student_with_a_password_and_no_slip_is_in_the_room_and_can_get_a_pin(self):
        TermPin.objects.all().delete()
        HubPin.objects.all().delete()
        import_pack({**build_manifest(self.exam), 'pictures': {}})
        self.assertEqual([s['admission_no'] for s in room(self.exam_id)['students']], ['Q001'])
        self.assertIsNone(hub_sign_in('Q001', '000000'))
        self.assertIsNotNone(hub_sign_in('Q001', PASSWORD))
        pin = give_new_pin(self.exam_id, self.stu.pk)
        self.assertIsNotNone(hub_sign_in('Q001', pin))
        import_pack({**build_manifest(self.exam), 'pictures': {}})     # opening again keeps the given PIN
        self.assertIsNotNone(hub_sign_in('Q001', pin))

    def test_password_copies_are_wiped_a_day_after_the_exam_ends(self):
        HubPack.objects.update(end_time=timezone.now() - timedelta(hours=2))
        purge_old_logins()
        self.assertTrue(HubPin.objects.get().password_hash)             # a day's grace for more time
        HubPack.objects.update(end_time=timezone.now() - timedelta(days=2))
        purge_old_logins()
        self.assertEqual(HubPin.objects.get().password_hash, '')
        self.assertEqual(HubPack.objects.get().ciphertext, '')

    def test_an_exam_no_longer_on_the_hub_leaves_no_password_behind(self):
        HubPack.objects.all().delete()
        purge_old_logins()
        self.assertEqual(HubPin.objects.get().password_hash, '')

    @override_settings(HUB_MODE=False)
    def test_online_sign_in_is_unchanged(self):
        self.assertEqual(self.login(self.pin).status_code, 400)
        self.assertEqual(self.login(PASSWORD).status_code, 200)
