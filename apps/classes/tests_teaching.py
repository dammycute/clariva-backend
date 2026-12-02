"""Who teaches what (plan S5, tickets 1, 6, 7): a teacher can be set for one class of a year
group, the subject's own teacher stays the default for the rest, and the marks rules follow it."""
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class, TeachingAssignment
from apps.exams.models import Subject
from apps.grades.models import Grade
from apps.schools.models import School
from apps.students.models import StudentProfile
from django.test import TestCase


def make(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password='Some-pass-12345',
                                    role=role, school=school)


class TeachingBase(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='A', subdomain='tch-a')
        self.other = School.objects.create(name='B', subdomain='tch-b')
        self.admin = make('admin@a.test', 'school_admin', self.school)
        self.default_teacher = make('default@a.test', 'teacher', self.school)    # Subject.teacher
        self.b_teacher = make('btch@a.test', 'teacher', self.school)             # JSS1B only
        self.form_a = make('forma@a.test', 'teacher', self.school)               # form teacher of JSS1A
        self.nobody = make('nobody@a.test', 'teacher', self.school)
        self.outsider = make('out@b.test', 'teacher', self.other)

        self.class_a = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1',
                                            form_teacher=self.form_a)
        self.class_b = Class.objects.create(school=self.school, name='JSS1B', year_group='JSS1')
        self.class_ss = Class.objects.create(school=self.school, name='SS1A', year_group='SS1')
        self.maths = Subject.objects.create(school=self.school, name='Probe Maths', year_group='JSS1',
                                            teacher=self.default_teacher)
        self.english = Subject.objects.create(school=self.school, name='Probe English', year_group='JSS1')
        self.pupil_a = self.pupil('pa@a.test', self.class_a, 'A-1')
        self.pupil_b = self.pupil('pb@a.test', self.class_b, 'A-2')
        self.client = APIClient()

    def pupil(self, email, cls, admission):
        user = make(email, 'student', self.school)
        StudentProfile.objects.create(user=user, school=self.school, admission_no=admission, class_group=cls)
        return user

    def as_user(self, user):
        self.client.force_authenticate(user)
        return self.client

    def marks(self, student, subject=None, **extra):
        return {'student': str(student.id), 'subject': str((subject or self.maths).id),
                'term': '1st Term', 'academic_year': '2026/2027', 'ca1': 5, **extra}

    def save_marks(self, teacher, student, subject=None, term='1st Term'):
        return self.as_user(teacher).post('/api/grades/', self.marks(student, subject, term=term), format='json')

    def override_b(self):
        TeachingAssignment.objects.create(school=self.school, teacher=self.b_teacher,
                                          subject=self.maths, class_group=self.class_b)


class MarksAccessTest(TeachingBase):

    def test_the_subjects_own_teacher_still_covers_every_class_by_default(self):
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_a).status_code, 201)
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_b).status_code, 201)

    def test_a_class_with_its_own_teacher_is_no_longer_the_defaults(self):
        self.override_b()
        self.assertEqual(self.save_marks(self.b_teacher, self.pupil_b).status_code, 201)
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_b, term='2nd Term').status_code, 403)
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_a).status_code, 201)   # others unchanged

    def test_the_class_teacher_cannot_reach_the_other_class(self):
        self.override_b()
        self.assertEqual(self.save_marks(self.b_teacher, self.pupil_a).status_code, 403)

    def test_the_class_teacher_cannot_reach_another_subject(self):
        self.override_b()
        self.assertEqual(self.save_marks(self.b_teacher, self.pupil_b, self.english).status_code, 403)

    def test_a_teacher_with_no_link_cannot_enter_marks(self):
        self.assertEqual(self.save_marks(self.nobody, self.pupil_a).status_code, 403)

    def test_the_form_teacher_enters_any_subject_for_their_own_class_only(self):
        self.assertEqual(self.save_marks(self.form_a, self.pupil_a, self.english).status_code, 201)
        self.assertEqual(self.save_marks(self.form_a, self.pupil_b, self.english).status_code, 403)

    def test_another_schools_teacher_cannot_enter_marks(self):
        self.assertIn(self.save_marks(self.outsider, self.pupil_a).status_code, (400, 403))
        self.assertFalse(Grade.objects.filter(student=self.pupil_a).exists())

    def test_two_teachers_can_share_a_class(self):
        self.override_b()
        TeachingAssignment.objects.create(school=self.school, teacher=self.nobody,
                                          subject=self.maths, class_group=self.class_b)
        self.assertEqual(self.save_marks(self.nobody, self.pupil_b).status_code, 201)
        self.assertEqual(self.save_marks(self.b_teacher, self.pupil_b, term='2nd Term').status_code, 201)

    def test_changing_a_saved_row_follows_the_same_rule(self):
        self.override_b()
        self.save_marks(self.b_teacher, self.pupil_b)
        row = Grade.objects.get(student=self.pupil_b, subject=self.maths)
        res = self.as_user(self.default_teacher).patch(f'/api/grades/{row.id}/', {'ca1': 9}, format='json')
        self.assertIn(res.status_code, (403, 404))
        row.refresh_from_db()
        self.assertEqual(float(row.ca1), 5.0)


class WhatATeacherSeesTest(TeachingBase):

    def setUp(self):
        super().setUp()
        self.override_b()
        for student in (self.pupil_a, self.pupil_b):
            Grade.objects.create(school=self.school, student=student, subject=self.maths,
                                 term='1st Term', academic_year='2026/2027', ca1=5)

    def rows(self, teacher, path):
        res = self.as_user(teacher).get(path)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        return data['results'] if isinstance(data, dict) else data

    def test_marks_lists_are_limited_to_the_classes_a_teacher_teaches(self):
        mine = self.rows(self.b_teacher, '/api/grades/?page_size=100')
        self.assertEqual({r['student'] for r in mine}, {str(self.pupil_b.id)})
        default = self.rows(self.default_teacher, '/api/grades/?page_size=100')
        self.assertEqual({r['student'] for r in default}, {str(self.pupil_a.id)})

    def test_a_form_teacher_sees_only_their_own_classs_marks(self):
        rows = self.rows(self.form_a, '/api/grades/?page_size=100')
        self.assertEqual({r['student'] for r in rows}, {str(self.pupil_a.id)})

    def test_a_teacher_with_no_link_sees_no_marks(self):
        self.assertEqual(self.rows(self.nobody, '/api/grades/?page_size=100'), [])

    def test_classes_for_me_include_taught_classes_not_only_form_classes(self):
        got = {r['name'] for r in self.rows(self.b_teacher, '/api/classes/?teacher_id=me&page_size=100')}
        self.assertEqual(got, {'JSS1B'})
        got = {r['name'] for r in self.rows(self.form_a, '/api/classes/?teacher_id=me&page_size=100')}
        self.assertEqual(got, {'JSS1A'})
        got = {r['name'] for r in self.rows(self.default_teacher, '/api/classes/?teacher_id=me&page_size=100')}
        self.assertEqual(got, {'JSS1A'})         # the default teacher keeps the classes without an override

    def test_subjects_for_me_include_assigned_subjects(self):
        self.assertTrue(Subject.objects.filter(pk=self.maths.pk).exists())
        names = {r['name'] for r in self.rows(self.b_teacher, '/api/exams/subjects/?teacher_id=me&page_size=100')}
        self.assertEqual(names, {'Probe Maths'})

    def test_students_of_a_taught_class_can_be_listed_and_other_classes_cannot(self):
        names = self.rows(self.b_teacher, f'/api/students/?class_id={self.class_b.id}&page_size=100')
        self.assertEqual(len(names), 1)
        self.assertEqual(self.rows(self.b_teacher, f'/api/students/?class_id={self.class_a.id}&page_size=100'), [])


class AssignApiTest(TeachingBase):

    def assign(self, user, **body):
        return self.as_user(user).post('/api/classes/assignments/assign/', body, format='json')

    def test_admin_gives_one_class_its_own_teacher(self):
        res = self.assign(self.admin, subject=str(self.maths.id), classes=[str(self.class_b.id)],
                          teacher=str(self.b_teacher.id))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(TeachingAssignment.objects.filter(
            teacher=self.b_teacher, subject=self.maths, class_group=self.class_b).exists())
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_b).status_code, 403)

    def test_assigning_a_class_again_replaces_its_teacher(self):
        self.override_b()
        self.assign(self.admin, subject=str(self.maths.id), classes=[str(self.class_b.id)],
                    teacher=str(self.nobody.id))
        got = list(TeachingAssignment.objects.filter(subject=self.maths, class_group=self.class_b)
                   .values_list('teacher_id', flat=True))
        self.assertEqual(got, [self.nobody.id])

    def test_the_same_teacher_for_every_class_sets_the_default_and_clears_overrides(self):
        self.override_b()
        res = self.assign(self.admin, subject=str(self.maths.id), classes='all', teacher=str(self.nobody.id))
        self.assertEqual(res.status_code, 200, res.content)
        self.maths.refresh_from_db()
        self.assertEqual(self.maths.teacher_id, self.nobody.id)
        self.assertFalse(TeachingAssignment.objects.filter(subject=self.maths).exists())
        self.assertEqual(self.save_marks(self.nobody, self.pupil_b).status_code, 201)
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_a).status_code, 403)

    def test_no_teacher_removes_the_override_so_the_default_applies(self):
        self.override_b()
        res = self.assign(self.admin, subject=str(self.maths.id), classes=[str(self.class_b.id)], teacher=None)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(TeachingAssignment.objects.filter(subject=self.maths).exists())
        self.assertEqual(self.save_marks(self.default_teacher, self.pupil_b).status_code, 201)

    def test_a_teacher_cannot_assign(self):
        res = self.assign(self.default_teacher, subject=str(self.maths.id), classes=[str(self.class_b.id)],
                          teacher=str(self.default_teacher.id))
        self.assertEqual(res.status_code, 403)

    def test_a_class_of_another_year_group_is_refused(self):
        res = self.assign(self.admin, subject=str(self.maths.id), classes=[str(self.class_ss.id)],
                          teacher=str(self.b_teacher.id))
        self.assertEqual(res.status_code, 400)
        self.assertIn('year group', res.json()['error'].lower())
        self.assertFalse(TeachingAssignment.objects.exists())

    def test_people_and_records_of_another_school_are_refused(self):
        foreign_class = Class.objects.create(school=self.other, name='JSS1A', year_group='JSS1')
        foreign_subject = Subject.objects.create(school=self.other, name='Probe Maths', year_group='JSS1')
        for body in [
            {'subject': str(self.maths.id), 'classes': [str(self.class_b.id)], 'teacher': str(self.outsider.id)},
            {'subject': str(self.maths.id), 'classes': [str(foreign_class.id)], 'teacher': str(self.b_teacher.id)},
            {'subject': str(foreign_subject.id), 'classes': [str(self.class_b.id)], 'teacher': str(self.b_teacher.id)},
        ]:
            self.assertEqual(self.assign(self.admin, **body).status_code, 400, body)
        self.assertFalse(TeachingAssignment.objects.exists())

    def test_only_teaching_staff_can_be_chosen(self):
        res = self.assign(self.admin, subject=str(self.maths.id), classes=[str(self.class_b.id)],
                          teacher=str(self.pupil_a.id))
        self.assertEqual(res.status_code, 400)

    def test_nothing_is_saved_when_one_class_is_wrong(self):
        res = self.assign(self.admin, subject=str(self.maths.id),
                          classes=[str(self.class_b.id), str(self.class_ss.id)], teacher=str(self.b_teacher.id))
        self.assertEqual(res.status_code, 400)
        self.assertFalse(TeachingAssignment.objects.exists())


class GridTest(TeachingBase):

    def grid(self, user, query='?year_group=JSS1'):
        return self.as_user(user).get(f'/api/classes/assignments/grid/{query}')

    def test_the_grid_shows_the_effective_teacher_for_every_class_and_subject(self):
        self.override_b()
        data = self.grid(self.admin).json()
        self.assertEqual({c['name'] for c in data['classes']}, {'JSS1A', 'JSS1B'})
        maths = next(s for s in data['subjects'] if s['name'] == 'Probe Maths')
        cells = {c['class_id']: c for c in maths['cells']}
        self.assertEqual(cells[str(self.class_a.id)]['teacher_id'], str(self.default_teacher.id))
        self.assertFalse(cells[str(self.class_a.id)]['is_override'])
        self.assertEqual(cells[str(self.class_b.id)]['teacher_id'], str(self.b_teacher.id))
        self.assertTrue(cells[str(self.class_b.id)]['is_override'])
        english = next(s for s in data['subjects'] if s['name'] == 'Probe English')
        self.assertTrue(all(c['teacher_id'] is None for c in english['cells']))

    def test_the_grid_lists_each_classs_form_teacher(self):
        data = self.grid(self.admin).json()
        form = {c['name']: c['form_teacher'] for c in data['classes']}
        self.assertEqual(form['JSS1A'], str(self.form_a.id))
        self.assertIsNone(form['JSS1B'])

    def test_a_teacher_cannot_open_the_grid(self):
        self.assertEqual(self.grid(self.default_teacher).status_code, 403)

    def test_another_school_sees_none_of_it(self):
        other_admin = make('admin@b.test', 'school_admin', self.other)
        data = self.grid(other_admin, '').json()
        self.assertEqual(data['classes'], [])
        mine = {str(self.maths.id), str(self.english.id)}
        shown = {s['id'] for s in data['subjects']} | {s['id'] for s in data['unmatched_subjects']}
        self.assertFalse(mine & shown)
        self.assertTrue(data['subjects'])               # their own starter subjects are theirs to see

    def test_subjects_that_match_no_level_are_listed_as_unmatched(self):
        Subject.objects.create(school=self.school, name='Probe Typed Wrongly', year_group='Yr 99')
        data = self.grid(self.admin, '').json()
        self.assertIn('Probe Typed Wrongly', [s['name'] for s in data['unmatched_subjects']])
        self.assertNotIn('Probe Maths', [s['name'] for s in data['unmatched_subjects']])


class AssignmentRecordTest(TeachingBase):

    def test_a_teacher_reads_only_their_own_assignments(self):
        self.override_b()
        res = self.as_user(self.b_teacher).get('/api/classes/assignments/?page_size=100')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        rows = data['results'] if isinstance(data, dict) else data
        self.assertEqual(len(rows), 1)
        res = self.as_user(self.nobody).get('/api/classes/assignments/?page_size=100')
        data = res.json()
        self.assertEqual(len(data['results'] if isinstance(data, dict) else data), 0)

    def test_a_teacher_cannot_write_an_assignment_directly(self):
        res = self.as_user(self.b_teacher).post('/api/classes/assignments/', {
            'teacher': str(self.b_teacher.id), 'subject': str(self.maths.id),
            'class_group': str(self.class_b.id)}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_the_same_teacher_cannot_be_listed_twice_for_a_class_and_subject(self):
        self.override_b()
        with self.assertRaises(Exception):
            TeachingAssignment.objects.create(school=self.school, teacher=self.b_teacher,
                                              subject=self.maths, class_group=self.class_b)

    def test_deleting_a_class_removes_its_assignments(self):
        empty = Class.objects.create(school=self.school, name='JSS1C', year_group='JSS1')
        TeachingAssignment.objects.create(school=self.school, teacher=self.b_teacher,
                                          subject=self.maths, class_group=empty)
        empty.delete()
        self.assertFalse(TeachingAssignment.objects.exists())


class SubjectGroupTest(TeachingBase):
    """Optional subject groups for senior secondary streams (decision D4)."""

    def setUp(self):
        super().setUp()
        self.physics = Subject.objects.create(school=self.school, name='Probe Physics', year_group='SS1')
        self.biology = Subject.objects.create(school=self.school, name='Probe Biology', year_group='SS1')
        self.economics = Subject.objects.create(school=self.school, name='Probe Economics', year_group='SS1')
        self.ss_pupil = self.pupil('ss@a.test', self.class_ss, 'A-9')
        self.ss_pupil2 = self.pupil('ss2@a.test', self.class_ss, 'A-10')

    def make_group(self, **extra):
        body = {'name': 'Science', 'year_group': 'SS1',
                'subjects': [str(self.physics.id), str(self.biology.id)], **extra}
        return self.as_user(self.admin).post('/api/classes/subject-groups/', body, format='json')

    def test_admin_makes_a_group_of_subjects(self):
        res = self.make_group()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(len(res.json()['subjects']), 2)

    def test_a_subject_from_another_year_group_or_school_is_refused(self):
        res = self.make_group(subjects=[str(self.maths.id)])
        self.assertEqual(res.status_code, 400)
        foreign = Subject.objects.create(school=self.other, name='Probe Physics', year_group='SS1')
        self.assertEqual(self.make_group(subjects=[str(foreign.id)]).status_code, 400)

    def test_a_teacher_cannot_make_a_group(self):
        res = self.as_user(self.default_teacher).post('/api/classes/subject-groups/', {
            'name': 'Science', 'year_group': 'SS1', 'subjects': [str(self.physics.id)]}, format='json')
        self.assertEqual(res.status_code, 403)

    def test_applying_a_group_ticks_its_subjects_for_the_students(self):
        group_id = self.make_group().json()['id']
        from apps.exams.models import StudentSubject
        res = self.as_user(self.admin).post(f'/api/classes/subject-groups/{group_id}/apply/', {
            'students': [str(self.ss_pupil.id)], 'academic_year': '2026/2027'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        got = set(StudentSubject.objects.filter(student=self.ss_pupil).values_list('subject__name', flat=True))
        self.assertEqual(got, {'Probe Physics', 'Probe Biology'})
        self.assertFalse(StudentSubject.objects.filter(student=self.ss_pupil2).exists())

    def test_applying_twice_adds_nothing_new(self):
        group_id = self.make_group().json()['id']
        from apps.exams.models import StudentSubject
        for _ in range(2):
            self.as_user(self.admin).post(f'/api/classes/subject-groups/{group_id}/apply/', {
                'students': [str(self.ss_pupil.id)], 'academic_year': '2026/2027'}, format='json')
        self.assertEqual(StudentSubject.objects.filter(student=self.ss_pupil).count(), 2)

    def test_a_whole_class_can_be_given_the_group(self):
        group_id = self.make_group().json()['id']
        from apps.exams.models import StudentSubject
        res = self.as_user(self.admin).post(f'/api/classes/subject-groups/{group_id}/apply/', {
            'class_id': str(self.class_ss.id), 'academic_year': '2026/2027'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(StudentSubject.objects.filter(subject=self.physics).count(), 2)

    def test_students_of_another_school_are_refused(self):
        group_id = self.make_group().json()['id']
        stranger = make('stranger@b.test', 'student', self.other)
        res = self.as_user(self.admin).post(f'/api/classes/subject-groups/{group_id}/apply/', {
            'students': [str(stranger.id)], 'academic_year': '2026/2027'}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_applying_needs_a_year(self):
        group_id = self.make_group().json()['id']
        res = self.as_user(self.admin).post(f'/api/classes/subject-groups/{group_id}/apply/', {
            'students': [str(self.ss_pupil.id)]}, format='json')
        self.assertEqual(res.status_code, 400)
