"""Deleting must not wipe history (review finding P1-03, owner rule R8)."""
from datetime import date

from django.core.cache import cache
from django.db import transaction
from django.db.models import RestrictedError
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.audit.models import ActivityLog
from apps.classes.models import Class
from apps.exams.models import Exam, ExamAnswer, ExamSession, Question, Subject
from apps.fees.models import FeeInvoice
from apps.grades.models import Grade
from apps.schools.models import School
from apps.staff.models import TeacherProfile
from apps.students.models import StudentProfile


class HistoryProtectionTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='History', subdomain='history', status='active')
        self.admin = self._user('boss', 'school_admin')
        self.platform = User.objects.create_user(
            username='root', email='root@history.test', password='Long-enough-1', role='super_admin')
        self.teacher = self._user('teacher', 'teacher')
        TeacherProfile.objects.create(user=self.teacher, school=self.school, status='active')
        self.cls = Class.objects.create(school=self.school, name='SS1A', year_group='SS1')
        self.maths = Subject.objects.create(school=self.school, name='Maths', year_group='SS1')
        self.pupil = self._student('pupil')
        self.grade = Grade.objects.create(school=self.school, student=self.pupil, subject=self.maths,
                                          term='1st Term', academic_year='2025/2026', ca1=9)
        self.mark = Attendance.objects.create(school=self.school, student=self.pupil, class_group=self.cls,
                                              date=date(2026, 1, 12), status='present', marked_by=self.teacher)

    def _user(self, name, role):
        return User.objects.create_user(
            username=name, email=f'{name}@history.test', password='Long-enough-1', role=role, school=self.school)

    def _student(self, name):
        user = self._user(name, 'student')
        StudentProfile.objects.create(user=user, school=self.school, admission_no=name,
                                      class_group=self.cls, student_status='active')
        return user

    def _delete(self, path, who=None):
        self.client.force_authenticate(who or self.admin)
        return self.client.delete(path)

    def _intact(self):
        self.assertTrue(Grade.objects.filter(pk=self.grade.pk).exists())
        self.assertTrue(Attendance.objects.filter(pk=self.mark.pk).exists())

    def test_a_student_with_history_is_archived_and_cannot_sign_in(self):
        reply = self._delete(f'/api/students/{self.pupil.id}/')
        self.assertEqual(reply.status_code, 200, getattr(reply, 'data', None))
        self.assertTrue(reply.data['archived'])
        self._intact()
        self.pupil.refresh_from_db()
        self.assertFalse(self.pupil.is_active)
        self.assertEqual(self.pupil.student_profile.student_status, 'withdrawn')

    def test_archiving_keeps_a_status_that_already_blocks(self):
        profile = self.pupil.student_profile
        profile.student_status = 'graduated'
        profile.save()
        self._delete(f'/api/students/{self.pupil.id}/')
        profile.refresh_from_db()
        self.assertEqual(profile.student_status, 'graduated')

    def test_a_student_added_by_mistake_can_still_be_deleted(self):
        mistake = self._student('mistake')
        # an unpaid bill made automatically is not history
        FeeInvoice.objects.create(school=self.school, student=mistake, amount_due=100)
        self.assertEqual(self._delete(f'/api/students/{mistake.id}/').status_code, 204)
        self.assertFalse(User.objects.filter(pk=mistake.pk).exists())

    def test_staff_with_history_are_archived_and_new_staff_are_deleted(self):
        reply = self._delete(f'/api/staff/{self.teacher.id}/')
        self.assertEqual(reply.status_code, 200, getattr(reply, 'data', None))
        self.teacher.refresh_from_db()
        self.assertFalse(self.teacher.is_active)
        self.assertEqual(self.teacher.teacher_profile.status, 'inactive')
        self.mark.refresh_from_db()
        self.assertEqual(self.mark.marked_by_id, self.teacher.id)
        unused = self._user('unused', 'teacher')
        self.assertEqual(self._delete(f'/api/staff/{unused.id}/').status_code, 204)

    def test_a_subject_or_class_with_history_cannot_be_deleted(self):
        for path in (f'/api/exams/subjects/{self.maths.id}/', f'/api/classes/{self.cls.id}/'):
            reply = self._delete(path)
            self.assertEqual(reply.status_code, 409, path)
        self.assertFalse(ActivityLog.objects.filter(action__startswith='delete').exists())
        self._intact()
        self.assertEqual(Attendance.objects.get().class_group_id, self.cls.id)

    def test_an_empty_class_and_a_subject_without_marks_can_be_deleted(self):
        cls = Class.objects.create(school=self.school, name='SS1B', year_group='SS1')
        subject = Subject.objects.create(school=self.school, name='Art', year_group='SS1')
        Grade.objects.create(school=self.school, student=self.pupil, subject=subject,
                             term='1st Term', academic_year='2025/2026')
        self.assertEqual(self._delete(f'/api/classes/{cls.id}/').status_code, 204)
        self.assertEqual(self._delete(f'/api/exams/subjects/{subject.id}/').status_code, 204)

    def test_the_school_cannot_be_deleted_once_it_has_records(self):
        reply = self._delete(f'/api/schools/{self.school.id}/', self.platform)
        self.assertEqual(reply.status_code, 409)
        self._intact()
        empty = School.objects.create(name='Empty', subdomain='history-empty')
        self.assertEqual(self._delete(f'/api/schools/{empty.id}/', self.platform).status_code, 204)

    def test_a_trial_school_with_people_but_no_records_can_be_deleted(self):
        """Its admin has used the system and it has a class list, but nothing worth keeping."""
        trial = School.objects.create(name='Trial', subdomain='history-trial')
        owner = User.objects.create_user(username='owner', email='owner@history.test', password='Long-enough-1',
                                         role='school_admin', school=trial)
        ActivityLog.objects.create(school=trial, user=owner, action='create', model_name='Class')
        cls = Class.objects.create(school=trial, name='SS1A', year_group='SS1')
        pupil = User.objects.create_user(username='tp', email='tp@history.test', password='Long-enough-1',
                                         role='student', school=trial)
        StudentProfile.objects.create(user=pupil, school=trial, admission_no='TP1', class_group=cls)
        reply = self._delete(f'/api/schools/{trial.id}/', self.platform)
        self.assertEqual(reply.status_code, 204, getattr(reply, 'data', None))
        self.assertFalse(User.objects.filter(pk__in=[owner.pk, pupil.pk]).exists())
        self._intact()

    def test_the_rule_holds_outside_the_website_too(self):
        """Django admin and the command line delete the models directly."""
        exam = Exam.objects.create(school=self.school, title='Mid', subject=self.maths, duration_mins=10)
        question = Question.objects.create(school=self.school, exam=exam, body='?', correct_answer='a')
        session = ExamSession.objects.create(school=self.school, exam=exam, student=self.pupil)
        ExamAnswer.objects.create(session=session, question=question, answer='a')
        paid = FeeInvoice.objects.create(school=self.school, student=self.pupil, amount_due=100, amount_paid=50)
        for thing in (self.maths, self.cls, exam, question, paid, self.school, self.teacher, self.pupil,
                      Subject.objects.filter(pk=self.maths.pk), User.objects.filter(pk=self.pupil.pk)):
            with self.assertRaises((Exception, RestrictedError), msg=repr(thing)) as caught:
                with transaction.atomic():
                    thing.delete()
            self.assertIn(type(caught.exception).__name__, ('HistoryProtected', 'RestrictedError'))
        self._intact()
        self.assertEqual(ExamAnswer.objects.count(), 1)

    def test_an_attempt_can_still_be_reset(self):
        exam = Exam.objects.create(school=self.school, title='Mid', subject=self.maths, duration_mins=10)
        session = ExamSession.objects.create(school=self.school, exam=exam, student=self.pupil)
        session.delete()
        exam.delete()
