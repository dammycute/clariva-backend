"""P0-11: attendance corrections save, and only the right people make them (owner rule R7)."""
import io
from datetime import timedelta

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class
from apps.comms.models import Notification
from apps.schools.models import School
from apps.students.models import StudentProfile


def user(name, role, school):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password='x-Strong-pass-1',
                                    role=role, school=school)


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.school = School.objects.create(name='Mark', subdomain='mark-a')
        self.admin = user('admin', 'school_admin', self.school)
        self.teacher = user('teacher', 'teacher', self.school)
        self.other_teacher = user('other', 'teacher', self.school)
        self.student_user = user('s1', 'student', self.school)
        self.cls = Class.objects.create(school=self.school, name='K1', year_group='JSS1', form_teacher=self.teacher)
        self.cls2 = Class.objects.create(school=self.school, name='K2', year_group='JSS1',
                                         form_teacher=self.other_teacher)
        self.students = [self.student_user, user('s2', 'student', self.school)]
        for i, student in enumerate(self.students):
            StudentProfile.objects.create(user=student, school=self.school, admission_no=f'K-{i}', class_group=self.cls)
        self.outsider = user('s3', 'student', self.school)
        StudentProfile.objects.create(user=self.outsider, school=self.school, admission_no='K-9', class_group=self.cls2)

    def api(self, who):
        client = APIClient()
        client.force_authenticate(who)
        return client

    def mark(self, who=None, statuses=('present', 'present'), day=None, cls=None, records=None):
        if records is None:
            records = [{'student': str(s.id), 'status': st} for s, st in zip(self.students, statuses)]
        return self.api(who or self.teacher).post('/api/attendance/mark_class/', {
            'class_id': str((cls or self.cls).id), 'date': str(day or self.today), 'records': records}, format='json')

    def saved(self, day=None):
        return {a.student_id: a.status for a in Attendance.objects.filter(date=day or self.today)}


class MarkClassTest(Base):
    def test_a_correction_is_saved(self):
        first = self.mark(statuses=('present', 'present'))
        self.assertEqual((first.status_code, first.json()['created']), (200, 2), first.content)
        second = self.mark(statuses=('absent', 'present'))
        self.assertEqual((second.status_code, second.json()['updated'], second.json()['unchanged']), (200, 1, 1),
                         second.content)
        self.assertEqual(self.saved()[self.students[0].id], 'absent')
        self.assertEqual(Attendance.objects.count(), 2)

    def test_saving_twice_changes_nothing(self):
        self.mark()
        again = self.mark()
        self.assertEqual((again.json()['created'], again.json()['updated']), (0, 0))
        self.assertEqual(Attendance.objects.count(), 2)

    def test_a_correction_is_not_left_with_the_old_alert_only(self):
        self.mark(statuses=('present', 'present'))
        self.mark(statuses=('absent', 'present'))
        newest = Notification.objects.filter(recipient=self.students[0]).order_by('-created_at').first()
        self.assertIn('changed to absent', newest.message)

    def test_one_bad_row_saves_nothing(self):
        for bad in ({'student': str(self.outsider.id), 'status': 'present'},
                    {'student': str(self.students[1].id), 'status': 'asleep'},
                    {'student': 'nonsense', 'status': 'present'}):
            res = self.mark(records=[{'student': str(self.students[0].id), 'status': 'present'}, bad])
            self.assertEqual(res.status_code, 400, res.content)
        self.assertFalse(Attendance.objects.exists())

    def test_a_teacher_marks_only_their_own_class(self):
        self.assertEqual(self.mark(who=self.other_teacher).status_code, 403)
        self.assertFalse(Attendance.objects.exists())

    def test_a_teacher_has_seven_days(self):
        self.assertEqual(self.mark(day=self.today - timedelta(days=7)).status_code, 200)
        self.assertEqual(self.mark(day=self.today - timedelta(days=8)).status_code, 403)

    def test_the_school_admin_may_correct_any_past_day(self):
        self.assertEqual(self.mark(who=self.admin, day=self.today - timedelta(days=90)).status_code, 200)

    def test_nobody_marks_the_future(self):
        for who in (self.teacher, self.admin):
            self.assertEqual(self.mark(who=who, day=self.today + timedelta(days=1)).status_code, 400)

    def test_students_and_bursars_cannot_mark(self):
        for who in (self.students[0], user('b', 'bursary', self.school)):
            self.assertEqual(self.mark(who=who).status_code, 403)


class SingleRecordRoutesObeyTheSameRulesTest(Base):
    def record(self, **extra):
        data = dict(school=self.school, student=self.students[0], class_group=self.cls, date=self.today,
                    status='present')
        data.update(extra)
        return Attendance.objects.create(**data)

    def test_another_teacher_cannot_create_edit_or_delete(self):
        res = self.api(self.other_teacher).post('/api/attendance/', {
            'student': str(self.students[0].id), 'class_group': str(self.cls.id),
            'date': str(self.today), 'status': 'absent'}, format='json')
        self.assertEqual(res.status_code, 403, res.content)
        row = self.record()
        client = self.api(self.other_teacher)
        self.assertIn(client.patch(f'/api/attendance/{row.id}/', {'status': 'absent'}, format='json').status_code,
                      (403, 404))
        self.assertIn(client.delete(f'/api/attendance/{row.id}/').status_code, (403, 404))
        self.assertEqual(Attendance.objects.get().status, 'present')

    def test_old_records_are_closed_to_the_teacher(self):
        row = self.record(date=self.today - timedelta(days=30))
        client = self.api(self.teacher)
        self.assertEqual(client.patch(f'/api/attendance/{row.id}/', {'status': 'absent'}, format='json').status_code, 403)
        self.assertEqual(client.delete(f'/api/attendance/{row.id}/').status_code, 403)

    def test_a_teacher_cannot_move_a_recent_record_to_an_old_day(self):
        row = self.record()
        res = self.api(self.teacher).patch(f'/api/attendance/{row.id}/',
                                           {'date': str(self.today - timedelta(days=30))}, format='json')
        self.assertEqual(res.status_code, 403, res.content)

    def test_a_teacher_with_no_class_sees_no_attendance(self):
        self.record()
        loose = user('loose', 'teacher', self.school)
        body = self.api(loose).get('/api/attendance/').json()
        self.assertEqual(body if isinstance(body, list) else body['results'], [])


class DuplicateReportTest(Base):
    def test_it_counts_days_marked_twice_and_changes_nothing(self):
        for cls in (self.cls, None):
            Attendance.objects.create(school=self.school, student=self.students[0], class_group=cls,
                                      date=self.today, status='present')
        out = io.StringIO()
        call_command('report_duplicate_attendance', stdout=out)
        self.assertIn('1 student-day(s) have more than one record', out.getvalue())
        self.assertEqual(Attendance.objects.count(), 2)
