"""Plan S13: an exam's classes must take its subject, and a teacher must teach them."""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class, TeachingAssignment
from apps.exams.models import Exam, Question, Subject
from apps.exams.views import exam_rule_problems
from apps.schools.models import School
from apps.teaching import class_takes_subject, classes_taking_subject


def user(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


class Base(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Rules School', subdomain='rules-a')
        self.admin = user('admin@r.test', 'school_admin', self.school)
        self.teacher = user('t1@r.test', 'teacher', self.school)
        self.colleague = user('t2@r.test', 'teacher', self.school)
        self.a = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.b = Class.objects.create(school=self.school, name='JSS1B', year_group='JSS 1')   # spaced the other way
        self.c = Class.objects.create(school=self.school, name='JSS2A', year_group='JSS2')
        self.maths = Subject.objects.create(school=self.school, name='Rule Maths', year_group='JSS1', teacher=self.teacher)
        self.everyone = Subject.objects.create(school=self.school, name='Rule Assembly', teacher=self.teacher)
        self.api = APIClient()

    def post(self, who, classes, subject=None, **extra):
        self.api.force_authenticate(who)
        body = {'title': 'Test', 'subject': str((subject or self.maths).id), 'duration_mins': 30,
                'classes': [str(c.id) for c in classes], 'component': 'ca1', **extra}
        return self.api.post('/api/exams/exams/', body, format='json')


class WhichClassesTakeASubjectTest(Base):
    def test_a_class_takes_a_subject_of_its_year_group_however_the_year_is_spaced(self):
        self.assertTrue(class_takes_subject(self.a, self.maths))
        self.assertTrue(class_takes_subject(self.b, self.maths))
        self.assertFalse(class_takes_subject(self.c, self.maths))

    def test_a_subject_with_no_year_group_is_open_to_every_class(self):
        self.assertTrue(all(class_takes_subject(c, self.everyone) for c in (self.a, self.b, self.c)))

    def test_the_list_of_classes_for_a_subject_stays_in_the_school(self):
        other = School.objects.create(name='Other', subdomain='rules-b')
        Class.objects.create(school=other, name='JSS1A', year_group='JSS1')
        self.assertEqual({c.name for c in classes_taking_subject(self.maths)}, {'JSS1A', 'JSS1B'})


class MakingAnExamTest(Base):
    def test_a_class_that_does_not_take_the_subject_is_refused_with_its_name(self):
        res = self.post(self.admin, [self.a, self.c])
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('JSS2A does not take Rule Maths', str(res.json()))
        self.assertFalse(Exam.objects.exists())

    def test_classes_that_take_it_are_accepted(self):
        self.assertEqual(self.post(self.admin, [self.a, self.b]).status_code, 201)

    def test_a_teacher_may_use_only_the_classes_they_teach_the_subject_in(self):
        TeachingAssignment.objects.create(school=self.school, teacher=self.colleague, subject=self.maths, class_group=self.b)
        self.assertEqual(self.post(self.teacher, [self.a]).status_code, 201)
        res = self.post(self.teacher, [self.a, self.b])
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('You do not teach Rule Maths in JSS1B', str(res.json()))

    def test_an_admin_is_not_held_to_the_teaching_rule_but_is_to_the_class_rule(self):
        TeachingAssignment.objects.create(school=self.school, teacher=self.colleague, subject=self.maths, class_group=self.b)
        self.assertEqual(self.post(self.admin, [self.a, self.b]).status_code, 201)

    def test_changing_the_classes_of_a_saved_exam_is_checked_too(self):
        exam_id = self.post(self.admin, [self.a]).json()['id']
        res = self.api.patch(f'/api/exams/exams/{exam_id}/', {'classes': [str(self.c.id)]}, format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_publishing_checks_the_classes_again(self):
        exam = Exam.objects.create(school=self.school, title='Old', subject=self.maths, duration_mins=20, class_group=self.c)
        exam.classes.add(self.c)
        Question.objects.create(school=self.school, exam=exam, body='2+2?', question_type='short_answer', correct_answer='4')
        self.api.force_authenticate(self.admin)
        res = self.api.patch(f'/api/exams/exams/{exam.id}/', {'status': 'published'}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertIn('does not take', str(res.json()))

    def test_an_old_exam_that_breaks_the_rule_can_still_be_renamed(self):
        exam = Exam.objects.create(school=self.school, title='Old', subject=self.maths, duration_mins=20, class_group=self.c)
        exam.classes.add(self.c)
        self.api.force_authenticate(self.admin)
        res = self.api.patch(f'/api/exams/exams/{exam.id}/', {'title': 'Renamed'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)


class ReportOnOldExamsTest(Base):
    def old_exam(self):
        exam = Exam.objects.create(school=self.school, title='Old test', subject=self.maths, duration_mins=20, status='published', class_group=self.c)
        exam.classes.add(self.c)
        return exam

    def test_old_exams_that_break_the_rule_are_listed_and_not_changed(self):
        exam = self.old_exam()
        Exam.objects.create(school=self.school, title='Fine', subject=self.maths, duration_mins=20)
        rows = exam_rule_problems(self.school)
        self.assertEqual([r['title'] for r in rows], ['Old test'])
        exam.refresh_from_db()
        self.assertEqual((exam.status, exam.classes.count()), ('published', 1))

    def test_the_endpoint_is_for_school_admins_of_that_school_only(self):
        self.old_exam()
        self.api.force_authenticate(self.admin)
        self.assertEqual(len(self.api.get('/api/exams/exams/rule_problems/').json()), 1)
        self.api.force_authenticate(self.teacher)
        self.assertEqual(self.api.get('/api/exams/exams/rule_problems/').status_code, 403)
        other = School.objects.create(name='Other', subdomain='rules-b')
        stranger = user('a@o.test', 'school_admin', other)
        self.api.force_authenticate(stranger)
        self.assertEqual(self.api.get('/api/exams/exams/rule_problems/').json(), [])

    def test_the_command_lists_them_and_says_it_changed_nothing(self):
        self.old_exam()
        out = StringIO()
        call_command('check_exam_rules', stdout=out)
        self.assertIn('Old test', out.getvalue())
        self.assertIn('Nothing was changed', out.getvalue())


class StepOneChoicesTest(Base):
    def test_a_teacher_is_offered_only_the_subjects_and_classes_they_teach(self):
        TeachingAssignment.objects.create(school=self.school, teacher=self.colleague, subject=self.maths, class_group=self.b)
        self.api.force_authenticate(self.teacher)
        rows = self.api.get('/api/exams/exams/choices/').json()
        maths = [r for r in rows if r['name'] == 'Rule Maths'][0]
        self.assertEqual([c['name'] for c in maths['classes']], ['JSS1A'])        # JSS1B was given to a colleague
        self.assertNotIn('JSS2A', [c['name'] for r in rows if r['name'] == 'Rule Maths' for c in r['classes']])

    def test_an_admin_is_offered_every_subject_with_the_classes_that_take_it(self):
        self.api.force_authenticate(self.admin)
        rows = {r['name']: r for r in self.api.get('/api/exams/exams/choices/').json()}
        self.assertEqual([c['name'] for c in rows['Rule Maths']['classes']], ['JSS1A', 'JSS1B'])
        self.assertEqual(len(rows['Rule Assembly']['classes']), 3)

    def test_a_subject_with_no_classes_is_not_offered_and_students_get_nothing(self):
        Subject.objects.create(school=self.school, name='Rule Physics', year_group='SS3')
        self.api.force_authenticate(self.admin)
        self.assertNotIn('Rule Physics', [r['name'] for r in self.api.get('/api/exams/exams/choices/').json()])
        student = user('s@r.test', 'student', self.school)
        self.api.force_authenticate(student)
        self.assertEqual(self.api.get('/api/exams/exams/choices/').status_code, 403)


class PublishCheckTest(Base):
    def exam(self, **extra):
        exam = Exam.objects.create(school=self.school, title='Check me', subject=self.maths, duration_mins=30, component='ca1', **extra)
        exam.classes.add(self.a)
        return exam

    def question(self, exam, mark=2, **extra):
        return Question.objects.create(school=self.school, exam=exam, body='2+2?', question_type='short_answer',
                                       correct_answer='4', mark=mark, **extra)

    def get(self, exam, who=None):
        self.api.force_authenticate(who or self.admin)
        return self.api.get(f'/api/exams/exams/{exam.id}/publish_check/')

    def test_it_says_who_will_see_it_how_many_marks_and_where_the_score_goes(self):
        from apps.students.models import StudentProfile
        for n in range(3):
            StudentProfile.objects.create(user=user(f's{n}@r.test', 'student', self.school), school=self.school, admission_no=f'R-{n}', class_group=self.a)
        exam = self.exam()
        self.question(exam); self.question(exam, mark=3)
        data = self.get(exam).json()
        self.assertEqual((data['questions'], data['total_marks'], data['students'], data['classes']), (2, 5, 3, ['JSS1A']))
        self.assertEqual(data['counts_as'], 'Test 1')
        self.assertTrue(data['can_publish'])
        self.assertEqual(data['blocking'], [])

    def test_no_questions_blocks_publishing(self):
        data = self.get(self.exam()).json()
        self.assertFalse(data['can_publish'])
        self.assertIn('Add at least one question.', data['blocking'])

    def test_a_multiple_choice_question_with_no_options_blocks_publishing(self):
        exam = self.exam()
        self.question(exam, mark=1)
        Question.objects.create(school=self.school, exam=exam, body='Pick', question_type='mcq', options=[], correct_answer='A')
        self.assertIn('A multiple-choice question has no options.', self.get(exam).json()['blocking'])

    def test_an_exam_open_for_less_time_than_it_allows_is_a_warning_not_a_block(self):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        exam = self.exam(start_time=now, end_time=now + timedelta(minutes=10))
        self.question(exam)
        data = self.get(exam).json()
        self.assertTrue(data['can_publish'])
        self.assertTrue(any('open for 10 minutes' in w for w in data['warnings']))

    def test_another_exam_for_the_same_class_at_the_same_time_is_warned_about(self):
        from datetime import timedelta
        from django.utils import timezone
        now = timezone.now()
        clash = self.exam(start_time=now, end_time=now + timedelta(hours=1))
        clash.title = 'Same slot'; clash.save()
        mine = self.exam(start_time=now + timedelta(minutes=30), end_time=now + timedelta(hours=2))
        self.question(mine)
        warnings = self.get(mine).json()['warnings']
        self.assertTrue(any('Same slot' in w and 'JSS1A' in w for w in warnings), warnings)

    def test_a_teacher_cannot_check_another_teachers_exam_and_a_student_cannot_check_any(self):
        exam = self.exam()
        self.assertEqual(self.get(exam, self.colleague).status_code, 404)
        student = user('s@r.test', 'student', self.school)
        self.assertIn(self.get(exam, student).status_code, (403, 404))


class DuplicateForAnotherClassTest(Base):
    def test_a_copy_can_go_to_another_class_that_takes_the_subject(self):
        exam = Exam.objects.create(school=self.school, title='Original', subject=self.maths, duration_mins=30)
        exam.classes.add(self.a)
        Question.objects.create(school=self.school, exam=exam, body='2+2?', question_type='short_answer', correct_answer='4')
        self.api.force_authenticate(self.admin)
        res = self.api.post(f'/api/exams/exams/{exam.id}/duplicate/', {'classes': [str(self.b.id)]}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        copy = Exam.objects.get(pk=res.json()['id'])
        self.assertEqual([c.name for c in copy.classes.all()], ['JSS1B'])
        self.assertEqual((copy.status, Question.objects.filter(exam=copy).count()), ('draft', 1))

    def test_a_copy_for_a_class_that_does_not_take_the_subject_is_refused(self):
        exam = Exam.objects.create(school=self.school, title='Original', subject=self.maths, duration_mins=30)
        exam.classes.add(self.a)
        self.api.force_authenticate(self.admin)
        res = self.api.post(f'/api/exams/exams/{exam.id}/duplicate/', {'classes': [str(self.c.id)]}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertEqual(Exam.objects.count(), 1)

    def test_a_copy_for_a_class_of_another_school_is_refused(self):
        other = School.objects.create(name='Other', subdomain='rules-b')
        foreign = Class.objects.create(school=other, name='JSS1A', year_group='JSS1')
        exam = Exam.objects.create(school=self.school, title='Original', subject=self.maths, duration_mins=30)
        self.api.force_authenticate(self.admin)
        res = self.api.post(f'/api/exams/exams/{exam.id}/duplicate/', {'classes': [str(foreign.id)]}, format='json')
        self.assertEqual(res.status_code, 400, res.content)
