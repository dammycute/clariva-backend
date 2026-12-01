"""Grade entry: the marks the website sends are the marks that are saved.

The website used to send a `scores` object that the server silently dropped, so every
save stored a total of 0. These tests pin the one contract: ca1, ca2, assignment and
exam are the only writable marks, and the server calculates total and grade.
"""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import Subject
from apps.grades.models import Grade
from apps.schools.models import School, GradingConfig, DEFAULT_COMPONENTS, DEFAULT_GRADE_BOUNDARIES
from apps.students.models import StudentProfile


def make_user(email, role, school=None, **extra):
    return User.objects.create_user(
        username=email, email=email, password='x-Strong-pass-1', role=role, school=school, **extra
    )


class GradeTestBase(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='School A', subdomain='grades-a')
        self.other = School.objects.create(name='School B', subdomain='grades-b')
        GradingConfig.objects.get_or_create(
            school=self.school,
            defaults={'components': DEFAULT_COMPONENTS, 'grade_boundaries': DEFAULT_GRADE_BOUNDARIES},
        )
        GradingConfig.objects.get_or_create(
            school=self.other,
            defaults={'components': DEFAULT_COMPONENTS, 'grade_boundaries': DEFAULT_GRADE_BOUNDARIES},
        )

        self.admin = make_user('admin@a.test', 'school_admin', self.school)
        self.principal = make_user('principal@a.test', 'principal', self.school)
        self.teacher = make_user('teacher@a.test', 'teacher', self.school)
        self.other_teacher = make_user('teacher2@a.test', 'teacher', self.school)
        self.form_teacher = make_user('form@a.test', 'teacher', self.school)

        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1',
                                        form_teacher=self.form_teacher)
        self.other_cls = Class.objects.create(school=self.other, name='JSS1A', year_group='JSS1')

        # Names do not clash with the default subjects a new school receives.
        self.subject = Subject.objects.create(school=self.school, name='Probe Maths',
                                              year_group='JSS1', teacher=self.teacher)
        self.other_subject = Subject.objects.create(school=self.other, name='Probe Maths',
                                                   year_group='JSS1')
        self.unassigned_subject = Subject.objects.create(
            school=self.school, name='Probe English', year_group='JSS1', teacher=self.other_teacher,
        )

        self.student = make_user('stu@a.test', 'student', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school,
                                      admission_no='A-1', class_group=self.cls)
        self.student_b = make_user('stu@b.test', 'student', self.other)
        StudentProfile.objects.create(user=self.student_b, school=self.other,
                                      admission_no='B-1', class_group=self.other_cls)

        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def as_user(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def marks(self, **overrides):
        payload = {
            'student': str(self.student.id),
            'subject': str(self.subject.id),
            'term': '1st Term',
            'academic_year': '2025/2026',
            'ca1': 8, 'ca2': 9, 'assignment': 9, 'exam': 60,
        }
        payload.update(overrides)
        return payload

    def saved(self):
        return Grade.objects.get(student=self.student, subject=self.subject)

    def second_class_student(self):
        """A student in another class of the same year group."""
        other_class = Class.objects.create(school=self.school, name='JSS1B', year_group='JSS1')
        student = make_user('stu-1b@a.test', 'student', self.school)
        StudentProfile.objects.create(user=student, school=self.school,
                                      admission_no='A-9', class_group=other_class)
        return student


class MarksAreSavedTest(GradeTestBase):

    def test_the_marks_the_website_sends_are_saved(self):
        res = self.client.post('/api/grades/', self.marks(), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        row = self.saved()
        self.assertEqual(float(row.ca1), 8.0)
        self.assertEqual(float(row.exam), 60.0)
        self.assertEqual(float(row.total), 86.0)

    def test_the_response_returns_each_mark(self):
        res = self.client.post('/api/grades/', self.marks(), format='json').json()
        self.assertEqual(float(res['ca1']), 8.0)
        self.assertEqual(float(res['exam']), 60.0)
        self.assertEqual(float(res['total']), 86.0)
        self.assertEqual(res['grade'], 'A1')

    def test_a_blank_mark_is_not_a_zero(self):
        # A row with no marks is never created (review finding 7), so this clears a real row:
        # blank stays blank and the total goes with it, rather than becoming 0.
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5, exam=50,
        )
        res = self.client.patch(
            f'/api/grades/{row.id}/',
            {'ca1': None, 'ca2': None, 'assignment': None, 'exam': None}, format='json',
        )
        self.assertEqual(res.status_code, 200, res.content)
        row.refresh_from_db()
        self.assertIsNone(row.ca1)
        self.assertIsNone(row.total)
        self.assertIsNone(row.grade)

    def test_only_the_entered_marks_are_added(self):
        res = self.client.post('/api/grades/', self.marks(
            ca2=None, assignment=None, exam=None), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(float(self.saved().total), 8.0)

    def test_zero_is_a_real_mark(self):
        res = self.client.post('/api/grades/', self.marks(
            ca1=0, ca2=0, assignment=0, exam=0), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        row = self.saved()
        self.assertEqual(float(row.total), 0.0)
        self.assertEqual(row.grade, 'F9')

    def test_the_server_works_out_the_total_and_grade(self):
        res = self.client.post('/api/grades/', self.marks(total=99, grade='A1', ca1=3,
                                                          ca2=None, assignment=None, exam=None),
                               format='json')
        self.assertEqual(res.status_code, 201, res.content)
        row = self.saved()
        self.assertEqual(float(row.total), 3.0)
        self.assertNotEqual(row.grade, 'A1')

    def test_the_grade_letter_follows_the_schools_boundaries(self):
        GradingConfig.objects.filter(school=self.school).update(
            components=[{'key': 'ca1', 'label': 'CA 1', 'max': 10, 'enabled': True}],
            grade_boundaries=[{'name': 'A', 'min_pct': 50}, {'name': 'F', 'min_pct': 0}],
        )
        res = self.client.post('/api/grades/', self.marks(
            ca1=5, ca2=None, assignment=None, exam=None), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(self.saved().grade, 'A')

    def test_the_old_scores_object_is_refused_clearly(self):
        res = self.client.post('/api/grades/', {
            'student': str(self.student.id), 'subject': str(self.subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
            'scores': {'ca1': 8, 'exam': 60}, 'total': 68,
        }, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('ca1', str(res.json()).lower())

    def test_a_mark_above_the_maximum_is_refused(self):
        res = self.client.post('/api/grades/', self.marks(exam=999), format='json')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('exam', str(res.json()).lower())

    def test_a_negative_mark_is_refused(self):
        res = self.client.post('/api/grades/', self.marks(ca1=-1), format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_a_component_the_school_turned_off_is_refused(self):
        GradingConfig.objects.filter(school=self.school).update(components=[
            {'key': 'ca1', 'label': 'CA 1', 'max': 10, 'enabled': False},
            {'key': 'exam', 'label': 'Exam', 'max': 70, 'enabled': True},
        ])
        res = self.client.post('/api/grades/', self.marks(ca1=5, ca2=None, assignment=None),
                               format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_the_same_row_cannot_be_saved_twice(self):
        self.assertEqual(self.client.post('/api/grades/', self.marks(), format='json').status_code, 201)
        again = self.client.post('/api/grades/', self.marks(), format='json')
        self.assertEqual(again.status_code, 400, again.content)
        self.assertEqual(Grade.objects.filter(student=self.student, subject=self.subject).count(), 1)


class ApprovedMarksAreLockedTest(GradeTestBase):

    def test_an_approved_grade_cannot_be_changed_by_an_ordinary_save(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5, exam=50,
            results_status='approved',
        )
        res = self.client.patch(f'/api/grades/{row.id}/', {'exam': 70}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        row.refresh_from_db()
        self.assertEqual(float(row.exam), 50.0)

    def test_a_draft_grade_can_still_be_changed(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
        )
        res = self.client.patch(f'/api/grades/{row.id}/', {'exam': 70}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        row.refresh_from_db()
        self.assertEqual(float(row.total), 75.0)


class GradeTenancyTest(GradeTestBase):

    def test_another_schools_student_is_refused(self):
        res = self.client.post('/api/grades/', self.marks(student=str(self.student_b.id)),
                               format='json')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertFalse(Grade.objects.exists())

    def test_another_schools_subject_is_refused(self):
        res = self.client.post('/api/grades/', self.marks(subject=str(self.other_subject.id)),
                               format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_an_update_cannot_move_a_grade_to_another_schools_student(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
        )
        res = self.client.patch(f'/api/grades/{row.id}/', {'student': str(self.student_b.id)},
                                format='json')
        self.assertEqual(res.status_code, 400, res.content)
        row.refresh_from_db()
        self.assertEqual(row.student_id, self.student.id)

    def test_a_user_who_is_not_a_student_is_refused(self):
        res = self.client.post('/api/grades/', self.marks(student=str(self.teacher.id)),
                               format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_another_schools_grade_rows_are_not_listed(self):
        Grade.objects.create(school=self.other, student=self.student_b, subject=self.other_subject,
                             term='1st Term', academic_year='2025/2026', ca1=5)
        rows = self.client.get('/api/grades/').json()
        rows = rows if isinstance(rows, list) else rows.get('results', [])
        self.assertEqual(rows, [])

    def test_a_student_only_sees_their_own_marks(self):
        # approved: students see only approved marks, and this test is about whose marks
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=5, results_status='approved')
        other_student = make_user('stu2@a.test', 'student', self.school)
        StudentProfile.objects.create(user=other_student, school=self.school,
                                      admission_no='A-2', class_group=self.cls)
        Grade.objects.create(school=self.school, student=other_student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=7, results_status='approved')
        rows = self.as_user(self.student).get('/api/grades/').json()
        rows = rows if isinstance(rows, list) else rows.get('results', [])
        self.assertEqual([r['student'] for r in rows], [str(self.student.id)])


class WhoMayEnterMarksTest(GradeTestBase):

    def test_a_teacher_can_enter_marks_for_their_own_subject(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.marks(), format='json')
        self.assertEqual(res.status_code, 201, res.content)

    def test_a_teacher_cannot_enter_marks_for_another_teachers_subject(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.marks(
            subject=str(self.unassigned_subject.id)), format='json')
        self.assertEqual(res.status_code, 403, res.content)

    def test_a_form_teacher_can_enter_marks_for_their_own_class(self):
        res = self.as_user(self.form_teacher).post('/api/grades/', self.marks(
            subject=str(self.unassigned_subject.id)), format='json')
        self.assertEqual(res.status_code, 201, res.content)

    def test_a_teacher_cannot_edit_another_teachers_subject(self):
        row = Grade.objects.create(school=self.school, student=self.student,
                                   subject=self.unassigned_subject, term='1st Term',
                                   academic_year='2025/2026', ca1=5)
        res = self.as_user(self.teacher).patch(f'/api/grades/{row.id}/', {'exam': 20},
                                               format='json')
        # Either a refusal or "not found": a teacher must not see or change another's grade.
        self.assertIn(res.status_code, (403, 404), res.content)
        row.refresh_from_db()
        self.assertEqual(float(row.exam or 0), 0.0)

    def test_a_teacher_cannot_submit_another_teachers_subject(self):
        Grade.objects.create(school=self.school, student=self.student,
                             subject=self.unassigned_subject, term='1st Term',
                             academic_year='2025/2026', ca1=5)
        res = self.as_user(self.teacher).post('/api/grades/submit_class/', {
            'class_id': str(self.cls.id), 'subject_id': str(self.unassigned_subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 403, res.content)

    def test_a_teacher_can_submit_their_own_subject(self):
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=5)
        res = self.as_user(self.teacher).post('/api/grades/submit_class/', {
            'class_id': str(self.cls.id), 'subject_id': str(self.subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['submitted'], 1)

    def test_a_teacher_cannot_approve_marks(self):
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=5,
                             results_status='submitted')
        res = self.as_user(self.teacher).post('/api/grades/approve_class/', {
            'class_id': str(self.cls.id), 'subject_id': str(self.subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 403, res.content)

    def test_a_principal_can_still_submit_and_approve(self):
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026', ca1=5)
        body = {'class_id': str(self.cls.id), 'subject_id': str(self.subject.id),
                'term': '1st Term', 'academic_year': '2025/2026'}
        self.assertEqual(self.as_user(self.principal).post('/api/grades/submit_class/', body,
                                                           format='json').status_code, 200)
        res = self.as_user(self.principal).post('/api/grades/approve_class/', body, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['approved'], 1)

    def test_a_principal_cannot_touch_another_schools_class(self):
        Grade.objects.create(school=self.other, student=self.student_b, subject=self.other_subject,
                             term='1st Term', academic_year='2025/2026', ca1=5,
                             results_status='submitted')
        res = self.as_user(self.principal).post('/api/grades/approve_class/', {
            'class_id': str(self.other_cls.id), 'subject_id': str(self.other_subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 403, res.content)

    def test_a_student_cannot_write_marks(self):
        res = self.as_user(self.student).post('/api/grades/', self.marks(), format='json')
        self.assertEqual(res.status_code, 403)


class GradeReadFiltersTest(GradeTestBase):

    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
        )

    def rows(self, params):
        body = self.client.get('/api/grades/', params).json()
        return body if isinstance(body, list) else body.get('results', [])

    def test_class_filter_is_honoured(self):
        self.assertEqual(self.rows({'class_id': str(self.other_cls.id)}), [])

    def test_own_class_filter_returns_the_row(self):
        self.assertEqual(len(self.rows({'class_id': str(self.cls.id)})), 1)

    def test_subject_filter_is_honoured(self):
        self.assertEqual(self.rows({'subject': str(self.unassigned_subject.id)}), [])
        self.assertEqual(len(self.rows({'subject': str(self.subject.id)})), 1)

    def test_term_filter_is_honoured(self):
        self.assertEqual(self.rows({'term': '2nd Term'}), [])
        self.assertEqual(len(self.rows({'term': '1st Term'})), 1)


class EmptyGradeReportTest(GradeTestBase):
    """The report only counts; it never repairs or deletes."""

    def test_the_report_counts_rows_with_no_marks(self):
        from io import StringIO
        from django.core.management import call_command

        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2025/2026')
        Grade.objects.create(school=self.school, student=self.student,
                             subject=self.unassigned_subject, term='1st Term',
                             academic_year='2025/2026', ca1=5, exam=50)
        out = StringIO()
        call_command('report_empty_grades', stdout=out)
        text = out.getvalue()
        self.assertIn('1 grade row(s) have no marks', text)
        self.assertEqual(Grade.objects.count(), 2)


class GradeDeleteTest(GradeTestBase):
    """Finding 3: deleting a row must obey the same rules as saving it."""

    def test_a_teacher_cannot_delete_an_approved_grade(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5, exam=50,
            results_status='approved',
        )
        res = self.as_user(self.teacher).delete(f'/api/grades/{row.id}/')
        self.assertIn(res.status_code, (400, 403), res.content)
        self.assertTrue(Grade.objects.filter(pk=row.pk).exists())

    def test_a_form_teacher_cannot_delete_a_grade_from_another_class(self):
        row = Grade.objects.create(
            school=self.school, student=self.second_class_student(),
            subject=self.unassigned_subject, term='1st Term', academic_year='2025/2026', ca1=5,
        )
        res = self.as_user(self.form_teacher).delete(f'/api/grades/{row.id}/')
        self.assertIn(res.status_code, (403, 404), res.content)
        self.assertTrue(Grade.objects.filter(pk=row.pk).exists())

    def test_an_admin_can_still_delete_a_draft_grade(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
        )
        res = self.client.delete(f'/api/grades/{row.id}/')
        self.assertEqual(res.status_code, 204, res.content)
        self.assertFalse(Grade.objects.filter(pk=row.pk).exists())


class ApprovedMarksStayInPlaceTest(GradeTestBase):
    """Finding 4: an approved row may not move to another child or term."""

    def test_an_approved_grade_cannot_be_moved_to_another_student_and_term(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5, exam=50,
            results_status='approved',
        )
        other = self.second_class_student()
        res = self.client.patch(f'/api/grades/{row.id}/',
                                {'student': str(other.id), 'term': '2nd Term'}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        row.refresh_from_db()
        self.assertEqual(row.student_id, self.student.id)
        self.assertEqual(row.term, '1st Term')

    def test_an_approved_grade_cannot_be_moved_to_another_subject(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
            results_status='approved',
        )
        res = self.client.patch(f'/api/grades/{row.id}/',
                                {'subject': str(self.unassigned_subject.id)}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        row.refresh_from_db()
        self.assertEqual(row.subject_id, self.subject.id)


class RowPermissionFollowsTheOldRowTest(GradeTestBase):
    """Finding 5: a teacher cannot take another class's row by rewriting it."""

    def test_a_form_teacher_cannot_take_over_another_classs_row(self):
        other = self.second_class_student()
        row = Grade.objects.create(
            school=self.school, student=other,
            subject=self.unassigned_subject, term='1st Term', academic_year='2025/2026', exam=40,
        )
        res = self.as_user(self.form_teacher).patch(
            f'/api/grades/{row.id}/',
            {'student': str(self.student.id), 'exam': 1}, format='json',
        )
        self.assertIn(res.status_code, (403, 404), res.content)
        row.refresh_from_db()
        self.assertEqual(row.student_id, other.id)
        self.assertEqual(float(row.exam), 40.0)


class EmptyGradesTest(GradeTestBase):
    """Finding 7: a row with no marks at all is not a result."""

    def test_a_new_row_with_no_marks_is_not_created(self):
        res = self.as_user(self.teacher).post('/api/grades/', self.marks(
            ca1=None, ca2=None, assignment=None, exam=None), format='json')
        self.assertNotEqual(res.status_code, 201, res.content)
        self.assertFalse(Grade.objects.exists())

    def test_clearing_every_mark_on_an_existing_row_still_saves(self):
        row = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5, exam=50,
        )
        res = self.as_user(self.teacher).patch(
            f'/api/grades/{row.id}/', {'ca1': None, 'exam': None}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        row.refresh_from_db()
        self.assertIsNone(row.ca1)
        self.assertIsNone(row.total)

    def test_report_cards_leave_out_rows_with_no_marks(self):
        Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026',
        )
        res = self.client.post('/api/results/report-cards/generate/', {
            'class_id': str(self.cls.id), 'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['generated'], 0)

    def test_submitting_ignores_rows_with_no_marks(self):
        blank = Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026',
        )
        other_student = make_user('stu2@a.test', 'student', self.school)
        StudentProfile.objects.create(user=other_student, school=self.school,
                                      admission_no='A-2', class_group=self.cls)
        marked = Grade.objects.create(
            school=self.school, student=other_student, subject=self.subject,
            term='1st Term', academic_year='2025/2026', ca1=5,
        )
        res = self.as_user(self.teacher).post('/api/grades/submit_class/', {
            'class_id': str(self.cls.id), 'subject_id': str(self.subject.id),
            'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['submitted'], 1)
        blank.refresh_from_db()
        marked.refresh_from_db()
        self.assertEqual(blank.results_status, 'draft')
        self.assertEqual(marked.results_status, 'submitted')


class ReportCardMarksTest(GradeTestBase):
    """Finding 8: the report card keeps a blank mark blank and a real zero at zero."""

    def test_a_blank_mark_is_blank_and_a_zero_is_zero(self):
        from apps.exams.models import ReportCard

        Grade.objects.create(
            school=self.school, student=self.student, subject=self.subject,
            term='1st Term', academic_year='2025/2026',
            ca1=None, ca2=None, assignment=None, exam=0, results_status='approved',
        )
        res = self.client.post('/api/results/report-cards/generate/', {
            'class_id': str(self.cls.id), 'term': '1st Term', 'academic_year': '2025/2026',
        }, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        line = ReportCard.objects.get(student=self.student).grades[0]
        self.assertIsNone(line['scores']['ca1'])
        self.assertEqual(line['scores']['exam'], 0.0)
        self.assertEqual(line['total'], 0.0)


class GradeLetterWithoutSettingsTest(GradeTestBase):
    """Finding 9: a school that never saved grading settings still gets letters."""

    def test_a_saved_mark_gets_a_letter_on_the_default_boundaries(self):
        GradingConfig.objects.filter(school=self.school).delete()
        res = self.client.post('/api/grades/', self.marks(), format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['grade'], 'A1')
        self.assertEqual(self.saved().grade, 'A1')
