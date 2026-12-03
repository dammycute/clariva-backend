"""Several CBTs can count towards one part of the grade (CA 1, Assignment ...): the part is their average."""
from decimal import Decimal

from django.urls import reverse

from apps.exams import cbt
from apps.grades.models import Grade

from . import tests_cbt
from .models import Exam, ExamSession


class PartsBase(tests_cbt.CBTBase):

    def setUp(self):
        super().setUp()
        # a second test that also counts towards CA 1
        self.exam2 = self._exam('Maths Test B', 'ca1')
        self.term = dict(term='First term', academic_year='2025/2026')

    def _exam(self, title, component, release_mode='immediate', status='published'):
        exam = Exam.objects.create(
            school=self.school, title=title, subject=self.subject, duration_mins=30, pass_mark=40,
            status=status, component=component, term='First term', academic_year='2025/2026',
            release_mode=release_mode)
        exam.classes.add(self.cls_a)
        return exam

    def _sat(self, exam, score, total=6, student=None):
        session = ExamSession.objects.create(school=self.school, exam=exam, student=student or self.student,
                                             status='submitted', score=score, total_marks=total)
        cbt.post_grade(session)
        return session

    def _grade(self):
        return Grade.objects.get(student=self.student, subject=self.subject, **self.term)


class PartsFromManyCBTsTest(PartsBase):

    def test_two_tests_are_averaged_not_added(self):
        self._sat(self.exam, 3)     # half marks
        self._sat(self.exam2, 6)    # full marks
        self.assertEqual(self._grade().ca1, Decimal('7.50'))   # CA 1 is out of 10

    def test_a_test_the_student_did_not_sit_is_skipped_not_zero(self):
        self._sat(self.exam, 3)
        self.assertEqual(self._grade().ca1, Decimal('5.00'))

    def test_a_test_whose_scores_are_held_is_not_counted_yet(self):
        held = self._exam('Held', 'ca1', release_mode='on_release')
        self._sat(self.exam, 6)
        self._sat(held, 0)
        self.assertEqual(self._grade().ca1, Decimal('10.00'))

    def test_an_approved_grade_is_not_changed(self):
        self._sat(self.exam, 6)
        Grade.objects.filter(student=self.student).update(results_status='approved')
        self._sat(self.exam2, 0)
        self.assertEqual(self._grade().ca1, Decimal('10.00'))

    def test_marks_typed_by_hand_stay_when_no_test_counts_towards_the_part(self):
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject, ca2=Decimal('8'), **self.term)
        self._sat(self.exam, 6)
        grade = self._grade()
        self.assertEqual((grade.ca1, grade.ca2), (Decimal('10.00'), Decimal('8.00')))


class ChooseWhatCountsTest(PartsBase):

    def _list(self, user):
        return self.client_for(user).get(reverse('grade-assessments'), {
            'class_id': self.cls_a.pk, 'subject_id': self.subject.pk, **self.term})

    def _count(self, user, exam, component):
        return self.client_for(user).post(reverse('grade-count-assessment'), {
            'exam_id': str(exam.pk), 'class_id': str(self.cls_a.pk), 'component': component}, format='json')

    def test_the_teacher_sees_every_test_set_for_the_class(self):
        self._exam('Draft only', 'ca2', status='draft')
        self._sat(self.exam, 3)
        rows = self._list(self.teacher).json()
        self.assertEqual({r['title'] for r in rows}, {'Maths CA 1', 'Maths Test B'})
        first = next(r for r in rows if r['title'] == 'Maths CA 1')
        self.assertEqual((first['component'], first['taken'], first['students']), ('ca1', 1, 1))

    def test_moving_a_test_to_another_part_reworks_both_parts(self):
        self._sat(self.exam, 3)
        self._sat(self.exam2, 6)
        resp = self._count(self.teacher, self.exam2, 'assignment')
        self.assertEqual(resp.status_code, 200, resp.content)
        grade = self._grade()
        self.assertEqual((grade.ca1, grade.assignment), (Decimal('5.00'), Decimal('10.00')))

    def test_a_test_can_be_left_out_of_the_grade(self):
        self._sat(self.exam, 3)
        self.assertEqual(self._count(self.teacher, self.exam2, '').status_code, 200)
        self.exam2.refresh_from_db()
        self.assertIsNone(self.exam2.component)

    def test_an_unknown_part_is_refused(self):
        self.assertEqual(self._count(self.teacher, self.exam2, 'total').status_code, 400)

    def test_a_teacher_of_another_subject_cannot_see_or_change_it(self):
        self.assertEqual(self._list(self.other_teacher).status_code, 403)
        self.assertEqual(self._count(self.other_teacher, self.exam2, 'exam').status_code, 403)

    def test_students_and_the_bursar_cannot(self):
        for user in (self.student, self.bursar):
            self.assertIn(self._list(user).status_code, (403,))
            self.assertEqual(self._count(user, self.exam2, 'exam').status_code, 403)
