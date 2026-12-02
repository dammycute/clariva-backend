"""Reopening approved marks (owner decision D11): principal or school admin, with a reason."""
from apps.grades.models import Grade
from apps.grades.tests import GradeTestBase, make_user


class ReopenApprovedMarksTest(GradeTestBase):

    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
            results_status='approved', approved_by=self.principal,
        )
        self.body = {'class_id': str(self.cls.id), 'subject_id': str(self.subject.id),
                     'term': '1st Term', 'academic_year': '2025/2026',
                     'reason': 'Exam mark was typed wrongly'}

    def reopen(self, user, **changes):
        return self.as_user(user).post('/api/grades/reopen_class/', {**self.body, **changes},
                                       format='json')

    def test_principal_reopens_with_a_reason(self):
        res = self.reopen(self.principal)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['reopened'], 1)
        self.grade.refresh_from_db()
        self.assertEqual(self.grade.results_status, 'rejected')
        self.assertIsNone(self.grade.approved_by)
        self.assertIn('Exam mark was typed wrongly', self.grade.rejection_note)

    def test_school_admin_can_reopen(self):
        self.assertEqual(self.reopen(self.admin).status_code, 200)

    def test_a_reason_is_required(self):
        for reason in ('', '   ', None):
            res = self.reopen(self.principal, reason=reason)
            self.assertEqual(res.status_code, 400, res.content)
        self.grade.refresh_from_db()
        self.assertEqual(self.grade.results_status, 'approved')

    def test_teacher_and_student_cannot_reopen(self):
        for user in (self.teacher, self.student):
            self.assertEqual(self.reopen(user).status_code, 403)
        self.grade.refresh_from_db()
        self.assertEqual(self.grade.results_status, 'approved')

    def test_another_schools_principal_cannot_reopen(self):
        outsider = make_user('principal@b.test', 'principal', self.other)
        self.assertEqual(self.reopen(outsider).status_code, 403)
        self.grade.refresh_from_db()
        self.assertEqual(self.grade.results_status, 'approved')

    def test_only_approved_rows_are_touched(self):
        draft = Grade.objects.create(
            school=self.school, student=self.second_class_student(), subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=4, results_status='submitted')
        self.reopen(self.principal)
        draft.refresh_from_db()
        self.assertEqual(draft.results_status, 'submitted')

    def test_reopened_marks_can_be_corrected_and_approved_again(self):
        self.reopen(self.principal)
        res = self.as_user(self.teacher).patch(f'/api/grades/{self.grade.id}/', {'exam': 50},
                                               format='json')
        self.assertEqual(res.status_code, 200, res.content)
        for step in ('submit_class', 'approve_class'):
            body = {k: v for k, v in self.body.items() if k != 'reason'}
            user = self.teacher if step == 'submit_class' else self.principal
            self.assertEqual(self.as_user(user).post(f'/api/grades/{step}/', body,
                                                     format='json').status_code, 200)
        self.grade.refresh_from_db()
        self.assertEqual(self.grade.results_status, 'approved')
        self.assertEqual(float(self.grade.exam), 50.0)

    def test_the_teacher_can_read_the_return_note(self):
        self.reopen(self.principal)
        rows = self.as_user(self.teacher).get('/api/grades/', {
            'subject': str(self.subject.id), 'class_id': str(self.cls.id),
            'term': '1st Term', 'academic_year': '2025/2026'}).json()
        rows = rows['results'] if isinstance(rows, dict) else rows
        self.assertIn('typed wrongly', rows[0]['rejection_note'])
