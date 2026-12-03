"""A teacher's own split of the marks for their subject (CA 30 and exam 70, where the school uses 10/10/10/70)."""
from decimal import Decimal

from apps.exams.models import SubjectGrading
from apps.grades.models import Grade
from apps.grades.tests import GradeTestBase

THIRTY_SEVENTY = [
    {'key': 'ca1', 'label': 'CA 1', 'max': 15, 'enabled': True},
    {'key': 'ca2', 'label': 'CA 2', 'max': 15, 'enabled': True},
    {'key': 'assignment', 'label': 'Assignment', 'max': 0, 'enabled': False},
    {'key': 'exam', 'label': 'Exam', 'max': 70, 'enabled': True},
]
FORTY_SIXTY = [
    {'key': 'ca1', 'label': 'CA 1', 'max': 20, 'enabled': True},
    {'key': 'ca2', 'label': 'CA 2', 'max': 20, 'enabled': True},
    {'key': 'assignment', 'label': 'Assignment', 'max': 0, 'enabled': False},
    {'key': 'exam', 'label': 'Exam', 'max': 60, 'enabled': True},
]


class SubjectGradingTest(GradeTestBase):

    def url(self, subject=None):
        return f'/api/exams/subject-grading/{(subject or self.subject).id}/'

    def put(self, user, components, subject=None):
        return self.as_user(user).put(self.url(subject), {'components': components}, format='json')

    def test_a_teacher_sets_the_split_for_their_own_subject_and_another_teacher_uses_a_different_one(self):
        self.assertEqual(self.put(self.teacher, THIRTY_SEVENTY).status_code, 200)
        self.assertEqual(self.put(self.other_teacher, FORTY_SIXTY, self.unassigned_subject).status_code, 200)
        a = self.as_user(self.teacher).get(self.url()).json()
        b = self.as_user(self.other_teacher).get(self.url(self.unassigned_subject)).json()
        self.assertTrue(a['is_custom'])
        self.assertEqual([c['max'] for c in a['components'] if c['enabled']], [15, 15, 70])
        self.assertEqual([c['max'] for c in b['components'] if c['enabled']], [20, 20, 60])
        self.assertEqual(a['total_possible'], 100)

    def test_a_teacher_cannot_change_a_subject_they_do_not_teach(self):
        res = self.put(self.teacher, FORTY_SIXTY, self.unassigned_subject)
        self.assertEqual(res.status_code, 403)
        self.assertFalse(SubjectGrading.objects.exists())
        self.assertEqual(self.as_user(self.student).put(self.url(), {'components': FORTY_SIXTY}, format='json').status_code, 403)

    def test_another_schools_subject_is_not_found(self):
        self.assertEqual(self.put(self.admin, FORTY_SIXTY, self.other_subject).status_code, 404)
        self.assertEqual(self.as_user(self.admin).get(self.url(self.other_subject)).status_code, 404)

    def test_the_admin_can_set_and_clear_it(self):
        self.assertEqual(self.put(self.admin, THIRTY_SEVENTY).status_code, 200)
        res = self.as_user(self.admin).delete(self.url())
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['is_custom'])

    def test_the_marks_must_add_up_to_the_school_total(self):
        bad = [dict(c) for c in THIRTY_SEVENTY]
        bad[3]['max'] = 60
        res = self.put(self.teacher, bad)
        self.assertEqual(res.status_code, 400)
        self.assertIn('add up to 100', res.json()['error'])
        self.assertEqual(self.put(self.teacher, []).status_code, 400)
        self.assertEqual(self.put(self.teacher, [{'key': 'bogus', 'label': 'x', 'max': 100}]).status_code, 400)

    def test_marks_are_checked_against_the_subjects_own_split(self):
        self.put(self.teacher, THIRTY_SEVENTY)
        ok = self.as_user(self.teacher).post('/api/grades/', self.marks(ca1=15, ca2=15, assignment=None, exam=70), format='json')
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(Decimal(str(ok.json()['total'])), Decimal('100'))
        too_big = self.as_user(self.teacher).post('/api/grades/', self.marks(ca1=16, assignment=None), format='json')
        self.assertEqual(too_big.status_code, 400)
        off = self.as_user(self.teacher).post('/api/grades/', self.marks(assignment=5), format='json')
        self.assertEqual(off.status_code, 400)

    def test_the_grade_letter_uses_the_school_scale_on_the_subjects_total(self):
        self.put(self.teacher, THIRTY_SEVENTY)
        res = self.as_user(self.teacher).post('/api/grades/', self.marks(ca1=15, ca2=15, assignment=None, exam=70), format='json')
        self.assertEqual(res.json()['grade'], 'A1')
        # CA 15 + CA 15 + exam 35 is 65 out of 100, whatever the split
        row = Grade.objects.get(pk=res.json()['id'])
        row.exam = Decimal('35')
        row.save()
        self.assertEqual(row.total, Decimal('65.00'))
        self.assertEqual(row.grade, 'B3')

    def test_other_subjects_keep_the_school_split(self):
        self.put(self.teacher, THIRTY_SEVENTY)
        res = self.as_user(self.other_teacher).post('/api/grades/', self.marks(subject=str(self.unassigned_subject.id), ca1=11, assignment=None), format='json')
        self.assertEqual(res.status_code, 400)           # the school's CA 1 is out of 10

    def test_the_split_cannot_change_under_marks_that_would_no_longer_fit(self):
        self.as_user(self.teacher).post('/api/grades/', self.marks(assignment=None, exam=70), format='json')
        res = self.put(self.teacher, FORTY_SIXTY)
        self.assertEqual(res.status_code, 400)
        self.assertIn('Correct those marks first', res.json()['error'])
        self.assertFalse(SubjectGrading.objects.exists())
