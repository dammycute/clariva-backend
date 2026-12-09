"""P0-09: a record may only point at people, classes and subjects of its own school."""
import io
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class
from apps.exams.models import Exam, Subject, TimeSlot, TimeTable
from apps.fees.models import FeeInvoice, FeeItem
from apps.schools.models import School
from apps.students.models import StudentProfile


def user(name, role, school=None):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password='x-Strong-pass-1',
                                    role=role, school=school)


class TwoSchools(TestCase):
    def setUp(self):
        self.a = School.objects.create(name='Cross A', subdomain='cross-a')
        self.b = School.objects.create(name='Cross B', subdomain='cross-b')
        self.admin = user('admin', 'school_admin', self.a)
        self.bursar = user('bursar', 'bursary', self.a)
        self.teacher = user('teacher', 'teacher', self.a)
        self.outsider = user('outsider', 'teacher', self.b)
        self.cls = Class.objects.create(school=self.a, name='X1', year_group='JSS1', form_teacher=self.teacher)
        self.cls_b = Class.objects.create(school=self.b, name='X1', year_group='JSS1')
        self.student = self.make_student('s-a', self.a, self.cls)
        self.student_b = self.make_student('s-b', self.b, self.cls_b)
        self.subject = Subject.objects.create(school=self.a, name='Probe A', year_group='JSS1', teacher=self.teacher)
        self.subject_b = Subject.objects.create(school=self.b, name='Probe B', year_group='JSS1')

    def make_student(self, name, school, cls):
        student = user(name, 'student', school)
        StudentProfile.objects.create(user=student, school=school, admission_no=name, class_group=cls)
        return student

    def api(self, who):
        client = APIClient()
        client.force_authenticate(who)
        return client

    def refused(self, res):
        self.assertEqual(res.status_code, 400, getattr(res, 'content', res))


class RelatedRecordsMustMatchTest(TwoSchools):
    def attendance(self, **extra):
        body = {'student': str(self.student.id), 'class_group': str(self.cls.id),
                'date': timezone.localdate().isoformat(), 'status': 'present'}
        body.update(extra)
        return self.api(self.teacher).post('/api/attendance/', body, format='json')

    def test_attendance_for_another_schools_student(self):
        self.refused(self.attendance(student=str(self.student_b.id)))
        self.assertFalse(Attendance.objects.exists())

    def test_attendance_for_another_schools_class(self):
        self.refused(self.attendance(class_group=str(self.cls_b.id)))

    def test_attendance_for_someone_who_is_not_a_student(self):
        self.refused(self.attendance(student=str(self.admin.id)))

    def test_the_server_records_who_marked(self):
        res = self.attendance(marked_by=str(self.outsider.id))
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Attendance.objects.get().marked_by_id, self.teacher.id)

    def test_a_form_teacher_from_another_school(self):
        self.refused(self.api(self.admin).patch(f'/api/classes/{self.cls.id}/',
                                                {'form_teacher': str(self.outsider.id)}, format='json'))

    def test_a_student_cannot_be_a_form_teacher(self):
        self.refused(self.api(self.admin).patch(f'/api/classes/{self.cls.id}/',
                                                {'form_teacher': str(self.student.id)}, format='json'))

    def test_create_level_with_a_non_teacher(self):
        res = self.api(self.admin).post('/api/classes/create_level/', {
            'year_group': 'JSS2', 'arms': ['A'], 'form_teacher': str(self.outsider.id)}, format='json')
        self.refused(res)
        self.assertFalse(Class.objects.filter(school=self.a, year_group='JSS2').exists())

    def test_a_subject_teacher_from_another_school(self):
        self.refused(self.api(self.admin).patch(f'/api/exams/subjects/{self.subject.id}/',
                                                {'teacher': str(self.outsider.id)}, format='json'))

    def test_a_bill_for_another_schools_student(self):
        self.refused(self.api(self.bursar).post('/api/fees/invoices/', {
            'student': str(self.student_b.id), 'amount_due': '500.00'}, format='json'))
        self.assertFalse(FeeInvoice.objects.exists())

    def test_a_bill_with_another_schools_fee(self):
        fee_b = FeeItem.objects.create(school=self.b, name='Theirs', amount=Decimal('10'))
        self.refused(self.api(self.bursar).post('/api/fees/invoices/', {
            'student': str(self.student.id), 'amount_due': '500.00', 'fee_item': str(fee_b.id)}, format='json'))
        self.refused(self.api(self.bursar).post('/api/fees/invoices/', {
            'student': str(self.student.id), 'amount_due': '500.00',
            'items': [{'fee_item': str(fee_b.id), 'amount_due': '500.00'}]}, format='json'))

    def test_a_fee_for_another_schools_class(self):
        self.refused(self.api(self.bursar).post('/api/fees/items/', {
            'name': 'Levy', 'amount': '100', 'class_group': str(self.cls_b.id)}, format='json'))

    def timetable(self, **extra):
        body = {'class_group': str(self.cls.id), 'term': '1st Term', 'academic_year': '2026/2027'}
        body.update(extra)
        return self.api(self.admin).post('/api/timetable/timetables/', body, format='json')

    def test_a_timetable_for_another_schools_class(self):
        self.refused(self.timetable(class_group=str(self.cls_b.id)))

    def test_a_timetable_period_with_another_schools_subject_or_teacher(self):
        slot = {'day': 0, 'period': 1, 'start_time': '08:00', 'end_time': '08:40'}
        self.refused(self.timetable(slots=[{**slot, 'subject': str(self.subject_b.id)}]))
        self.refused(self.timetable(slots=[{**slot, 'teacher': str(self.outsider.id)}]))
        self.assertFalse(TimeTable.objects.exists() or TimeSlot.objects.exists())

    def test_an_exam_for_another_schools_single_class(self):
        res = self.api(self.admin).post('/api/exams/exams/', {
            'title': 'T', 'subject': str(self.subject.id), 'duration_mins': 30,
            'class_group': str(self.cls_b.id)}, format='json')
        self.refused(res)
        self.assertFalse(Exam.objects.exists())

    def test_a_normal_request_still_works(self):
        res = self.timetable(slots=[{'day': 0, 'period': 1, 'start_time': '08:00', 'end_time': '08:40',
                                     'subject': str(self.subject.id), 'teacher': str(self.teacher.id)}])
        self.assertEqual(res.status_code, 201, res.content)

    def test_the_platform_admin_cannot_mix_schools_either(self):
        platform = user('platform', 'super_admin')
        self.refused(self.api(platform).patch(f'/api/classes/{self.cls.id}/',
                                              {'form_teacher': str(self.outsider.id)}, format='json'))


class PromotionTest(TwoSchools):
    def promote(self, ids, target):
        return self.api(self.admin).post('/api/students/promote/', {
            'student_ids': ids, 'target_class_id': target}, format='json')

    def class_of(self, student):
        return StudentProfile.objects.get(user=student).class_group_id

    def test_into_another_schools_class(self):
        self.refused(self.promote([str(self.student.id)], str(self.cls_b.id)))
        self.assertEqual(self.class_of(self.student), self.cls.id)

    def test_one_bad_student_moves_nobody(self):
        target = Class.objects.create(school=self.a, name='X2', year_group='JSS2')
        self.refused(self.promote([str(self.student.id), str(self.student_b.id)], str(target.id)))
        self.assertEqual(self.class_of(self.student), self.cls.id)

    def test_nonsense_ids_are_a_clear_error(self):
        self.refused(self.promote(['not-an-id'], str(self.cls.id)))
        self.refused(self.promote([str(self.student.id)], 'not-an-id'))

    def test_a_good_promotion_works(self):
        target = Class.objects.create(school=self.a, name='X3', year_group='JSS2')
        res = self.promote([str(self.student.id)], str(target.id))
        self.assertEqual((res.status_code, res.json()['promoted']), (200, 1), res.content)


class ReportExistingLinksTest(TwoSchools):
    def test_it_counts_and_changes_nothing(self):
        Class.objects.filter(pk=self.cls.pk).update(form_teacher=self.outsider)
        out = io.StringIO()
        call_command('report_cross_school_links', stdout=out)
        self.assertIn('classes.Class.form_teacher: 1', out.getvalue())
        self.assertEqual(Class.objects.get(pk=self.cls.pk).form_teacher_id, self.outsider.id)

    def test_clean_data_says_so(self):
        out = io.StringIO()
        call_command('report_cross_school_links', stdout=out)
        self.assertIn('No record points at another school', out.getvalue())
