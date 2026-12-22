"""The exam teacher's code alone opens an exam, and a student has one login (PIN) for all of a term's exams."""
from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.test import override_settings
from django.utils import timezone

from apps.exams.models import Exam, ExamSession, Question

from .invigilate import give_new_pin
from .local import import_pack, pin_sign_in
from .models import ExamPin, HubPin, HubUnlockLog, TermPin
from .packs import build_manifest
from .tests_packs import PackBase
from .tests_unlock import OpenExamBase
from .unlock import set_officer, unlock_exam


class TwoExamsMixin:
    """A second exam of the same term, for the same class."""

    def second_exam(self, **kwargs):
        exam = Exam.objects.create(school=self.school, title='Maths test', duration_mins=30, status='published',
                                   end_time=timezone.now() + timedelta(days=3), **kwargs)
        exam.classes.add(self.cls)
        Question.objects.create(school=self.school, exam=exam, body='3 + 3?', question_type='short_answer',
                                correct_answer='6')
        return exam

    def slips(self, exam, **body):
        return self.as_user(self.admin).post(f'/api/hub/exams/{exam.id}/slips/', body, format='json')


class TermSlipsTest(TwoExamsMixin, PackBase):

    def test_one_slip_covers_every_exam_of_the_term(self):
        maths = self.second_exam()
        first = self.slips(self.exam)
        self.assertEqual(len(first.data['slips']), 1)
        self.assertEqual(self.slips(maths).data['slips'], [])          # already has this term's login
        self.assertEqual(TermPin.objects.count(), 1)
        self.assertEqual(build_manifest(self.exam)['students'][0]['pin_hash'],
                         build_manifest(maths)['students'][0]['pin_hash'])
        status = self.as_user(self.admin).get(f'/api/hub/exams/{maths.id}/slips/').data
        self.assertEqual((status['students'], status['with_pin']), (1, 1))

    def test_another_term_has_its_own_login(self):
        self.slips(self.exam)
        from .models import OfflineBatch
        OfflineBatch.objects.create(school=self.school, term='2nd Term', academic_year='2026/2027', component='')
        later = self.second_exam(term='2nd Term', academic_year='2026/2027')
        self.assertEqual(len(self.slips(later).data['slips']), 1)
        self.assertEqual(TermPin.objects.count(), 2)

    def test_new_logins_are_refused_once_any_exam_of_the_term_is_open_on_a_hub(self):
        from .models import Hub, HubLogReceived
        maths = self.second_exam()
        self.slips(self.exam)
        HubLogReceived.objects.create(hub=Hub.objects.get(pk=self.hub_id), seq=1, at=timezone.now(),
                                      kind='exam_opened', exam_id=self.exam.id, prev_hash='', hash='x')
        self.assertEqual(self.slips(maths, replace=True).status_code, 409)


@override_settings(HUB_MODE=True)
class TeacherCodeTest(OpenExamBase):

    def test_the_exam_teachers_code_alone_opens_the_exam(self):
        pack = unlock_exam(self.exam_id, self.codes.officer_code)
        self.assertTrue(pack.unlocked_at)
        self.assertEqual(HubUnlockLog.objects.get().officer_name, pack.officer_name)
        self.assertEqual(HubUnlockLog.objects.get().principal_name, '')

    def test_the_local_screen_takes_one_code(self):
        res = self.local('unlock/', {'teacher': self.codes.officer_code})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertNotIn('principal', self.local('room/', {'pass': res.data['pass']}).data)

    def test_the_principal_holds_no_code(self):
        principal = self._user('princ', 'principal', self.school)
        self.assertEqual(self.as_user(principal).get('/api/hub/my-codes/').data['codes'], [])

    def test_an_older_hub_app_is_told_to_update(self):
        self.assertEqual(self.hub_get(f'/api/hub/packs/{self.exam.id}/').data['min_engine'], 2)


@override_settings(HUB_MODE=True)
class TermSignInTest(TwoExamsMixin, OpenExamBase):
    """Two exams of one term opened on the hub, one student, one PIN."""

    def setUp(self):
        super().setUp()
        self.maths = self.second_exam()
        set_officer(self.maths, self.teacher)
        unlock_exam(self.exam_id, self.codes.officer_code)
        Exam.objects.filter(pk=self.exam_id).update(start_time=timezone.now() - timedelta(hours=1))
        import_pack({**build_manifest(self.maths), 'pictures': {}})

    def signed_into(self, pin=None):
        found = pin_sign_in('Q001', pin or self.pin)
        return found and found[1]

    def submit(self, exam_id):
        ExamSession.objects.create(school=self.school, exam_id=exam_id, student=self.stu, status='submitted',
                                   started_at=timezone.now(), submitted_at=timezone.now())

    def test_the_same_pin_moves_on_to_the_next_exam(self):
        Exam.objects.filter(pk=self.maths.pk).update(start_time=timezone.now() + timedelta(days=1))
        self.assertEqual(self.signed_into(), str(self.exam_id))
        self.submit(self.exam_id)
        self.assertEqual(self.signed_into(), str(self.maths.id))

    def test_an_exam_being_written_comes_first(self):
        Exam.objects.filter(pk=self.maths.pk).update(start_time=timezone.now() - timedelta(minutes=5))
        ExamSession.objects.create(school=self.school, exam_id=self.exam_id, student=self.stu, status='active',
                                   started_at=timezone.now())
        self.assertEqual(self.signed_into(), str(self.exam_id))

    def test_the_exam_that_started_last_wins_over_an_older_one_never_taken(self):
        Exam.objects.filter(pk=self.maths.pk).update(start_time=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.signed_into(), str(self.maths.id))

    def test_a_closed_exam_is_passed_over(self):
        Exam.objects.filter(pk=self.maths.pk).update(status='closed', start_time=timezone.now())
        self.assertEqual(self.signed_into(), str(self.exam_id))

    def test_a_new_pin_for_a_lost_slip_works_for_all_the_terms_exams_and_survives_reopening(self):
        new = give_new_pin(self.exam_id, self.stu.pk)
        for row in HubPin.objects.filter(student_id=self.stu.pk):
            self.assertTrue(check_password(new, row.pin_hash))
        import_pack({**build_manifest(self.maths), 'pictures': {}})        # a pack carrying the old PIN again
        self.assertTrue(check_password(new, HubPin.objects.get(exam_id=self.maths.id).pin_hash))
        newer = give_new_pin(self.exam_id, self.stu.pk)
        import_pack({**build_manifest(self.maths), 'pictures': {}})
        self.assertTrue(check_password(newer, HubPin.objects.get(exam_id=self.maths.id).pin_hash))
        self.assertIsNone(pin_sign_in('Q001', self.pin) if self.pin not in (new, newer) else None)


class OldSlipsTest(PackBase):

    def test_results_of_an_exam_sat_with_an_old_per_exam_slip_are_still_taken(self):
        from .results import has_slip
        self.assertFalse(has_slip(self.exam, self.stu.pk))
        ExamPin.objects.create(school=self.school, exam=self.exam, student=self.stu, pin_hash='x')
        self.assertTrue(has_slip(self.exam, self.stu.pk))
        ExamPin.objects.all().delete()
        TermPin.objects.create(school=self.school, term='', academic_year='', student=self.stu, pin_hash='x')
        self.assertTrue(has_slip(self.exam, self.stu.pk))
