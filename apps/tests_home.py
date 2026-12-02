"""Plan S17: each role's home figures come from real records, of their own school only."""
import uuid
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class
from apps.exams.models import Exam, ExamSession, ReportCard, Subject
from apps.fees import payments
from apps.fees.models import FeeInvoice
from apps.grades.models import Grade
from apps.schools.models import School
from apps.students.models import StudentProfile

TERM = {'term': '1st Term', 'academic_year': '2026/2027'}


def person(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


class Base(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Home School', subdomain='home-a', current_term='1st Term', current_academic_year='2026/2027')
        self.other = School.objects.create(name='Other', subdomain='home-b', current_term='1st Term', current_academic_year='2026/2027')
        self.admin = person('admin@h.test', 'school_admin', self.school)
        self.principal = person('principal@h.test', 'principal', self.school)
        self.teacher = person('teacher@h.test', 'teacher', self.school)
        self.bursar = person('bursar@h.test', 'bursary', self.school)
        self.cls = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', form_teacher=self.teacher)
        self.maths = Subject.objects.create(school=self.school, name='Home Maths', year_group='JSS1', teacher=self.teacher)
        self.pupil = self.student('ada@h.test', 'H-1')
        self.api = APIClient()

    def student(self, email, adm, school=None, klass=None):
        school = school or self.school
        user = person(email, 'student', school)
        StudentProfile.objects.create(user=user, school=school, admission_no=adm, class_group=klass if klass is not None else (self.cls if school == self.school else None))
        return user

    def home(self, who):
        self.api.force_authenticate(who)
        return self.api.get('/api/home/')

    def grade(self, student, status, subject=None, school=None, **extra):
        return Grade.objects.create(school=school or self.school, student=student, subject=subject or self.maths, results_status=status,
                                    ca1=Decimal('5'), submitted_at=timezone.now() if status == 'submitted' else None, **TERM, **extra)


class PrincipalHomeTest(Base):
    def test_the_approval_queue_groups_submitted_marks_by_class_and_subject(self):
        second = self.student('bayo@h.test', 'H-2')
        self.grade(self.pupil, 'submitted'); self.grade(second, 'submitted')
        self.grade(self.student('chi@h.test', 'H-3'), 'draft'); self.grade(self.student('dayo@h.test', 'H-4'), 'approved')
        body = self.home(self.principal).json()
        self.assertEqual(len(body['waiting']), 1)
        self.assertEqual((body['waiting'][0]['class_name'], body['waiting'][0]['subject_name'], body['waiting'][0]['students']), ('JSS1A', 'Home Maths', 2))

    def test_another_term_and_another_school_are_left_out(self):
        self.grade(self.pupil, 'submitted')
        Grade.objects.filter(student=self.pupil).update(term='2nd Term')
        foreign_subject = Subject.objects.create(school=self.other, name='Other Maths', year_group='JSS1')
        foreign = self.student('x@o.test', 'O-1', school=self.other)
        self.grade(foreign, 'submitted', subject=foreign_subject, school=self.other)
        self.assertEqual(self.home(self.principal).json()['waiting'], [])

    def test_report_cards_waiting_to_be_released_are_counted(self):
        ReportCard.objects.create(school=self.school, student=self.pupil, grades=[], is_released=False, **TERM)
        self.assertEqual(self.home(self.principal).json()['cards_to_release'], 1)

    def test_the_admin_also_sees_what_needs_attention(self):
        self.student('loose@h.test', 'H-9', klass=None)
        StudentProfile.objects.filter(admission_no='H-9').update(class_group=None)
        Class.objects.create(school=self.school, name='JSS1B', year_group='JSS1')
        body = self.home(self.admin).json()
        self.assertEqual(body['attention'], {'students_without_class': 1, 'classes_without_form_teacher': 1})
        self.assertNotIn('attention', self.home(self.principal).json())


class TeacherHomeTest(Base):
    def test_it_lists_my_classes_with_attendance_and_unsent_marks(self):
        self.grade(self.pupil, 'draft')
        res = self.home(self.teacher).json()
        row = res['classes'][0]
        self.assertEqual((row['name'], row['attendance_taken'], row['marks_not_sent']), ('JSS1A', False, 1))
        Attendance.objects.create(school=self.school, student=self.pupil, class_group=self.cls, date=timezone.localdate(), status='present')
        self.assertTrue(self.home(self.teacher).json()['classes'][0]['attendance_taken'])

    def test_marks_sent_back_show_the_note(self):
        self.grade(self.pupil, 'rejected', rejection_note='Exam mark looks wrong')
        self.assertEqual(self.home(self.teacher).json()['sent_back'][0]['note'], 'Exam mark looks wrong')

    def test_a_teacher_sees_nothing_of_a_class_they_do_not_teach(self):
        colleague = person('t2@h.test', 'teacher', self.school)
        body = self.home(colleague).json()
        self.assertEqual((body['classes'], body['sent_back']), ([], []))

    def test_published_tests_for_my_subjects_are_counted(self):
        Exam.objects.create(school=self.school, title='T', subject=self.maths, duration_mins=20, status='published')
        Exam.objects.create(school=self.school, title='D', subject=self.maths, duration_mins=20, status='draft')
        self.assertEqual(self.home(self.teacher).json()['tests_published'], 1)


class BursarHomeTest(Base):
    def test_who_owes_how_much_and_what_came_in_today(self):
        owing = FeeInvoice.objects.create(school=self.school, student=self.pupil, amount_due=Decimal('50000'))
        FeeInvoice.objects.create(school=self.school, student=self.student('p@h.test', 'H-5'), amount_due=Decimal('1000'), amount_paid=Decimal('1000'))
        payments.record_payment(owing.pk, '20000', 'cash', 'R1', self.bursar, str(uuid.uuid4()))
        fees = self.home(self.bursar).json()['fees']
        self.assertEqual(fees['students_owing'], 1)
        self.assertEqual((fees['outstanding'], fees['received_today']), (30000.0, 20000.0))

    def test_a_reversal_takes_money_off_todays_figure(self):
        inv = FeeInvoice.objects.create(school=self.school, student=self.pupil, amount_due=Decimal('50000'))
        payment, _ = payments.record_payment(inv.pk, '20000', 'cash', 'R1', self.bursar, str(uuid.uuid4()))
        payments.reverse_payment(inv.pk, str(payment.pk), 'Mistake', self.bursar, str(uuid.uuid4()))
        self.assertEqual(self.home(self.bursar).json()['fees']['received_today'], 0.0)

    def test_another_schools_bills_are_not_counted(self):
        foreign = self.student('x@o.test', 'O-1', school=self.other)
        FeeInvoice.objects.create(school=self.other, student=foreign, amount_due=Decimal('9999'))
        self.assertEqual(self.home(self.bursar).json()['fees']['students_owing'], 0)


class StudentHomeTest(Base):
    def exam(self, **extra):
        exam = Exam.objects.create(school=self.school, title='Maths Test 1', subject=self.maths, duration_mins=20, status='published', **extra)
        exam.classes.add(self.cls)
        return exam

    def test_tests_to_do_are_listed_until_submitted(self):
        exam = self.exam()
        self.assertEqual([e['title'] for e in self.home(self.pupil).json()['exams_due']], ['Maths Test 1'])
        ExamSession.objects.create(school=self.school, exam=exam, student=self.pupil, status='submitted')
        self.assertEqual(self.home(self.pupil).json()['exams_due'], [])

    def test_a_test_for_another_class_is_not_listed(self):
        other_class = Class.objects.create(school=self.school, name='JSS2A', year_group='JSS2')
        exam = Exam.objects.create(school=self.school, title='Not mine', subject=self.maths, duration_mins=20, status='published')
        exam.classes.add(other_class)
        self.assertEqual(self.home(self.pupil).json()['exams_due'], [])

    def test_a_test_not_open_yet_says_so(self):
        self.exam(start_time=timezone.now() + timedelta(days=1))
        self.assertFalse(self.home(self.pupil).json()['exams_due'][0]['open'])


class WhoMayAskTest(Base):
    def test_parents_and_signed_out_people_get_nothing(self):
        parent = person('mum@h.test', 'parent', self.school)
        from rest_framework_simplejwt.tokens import RefreshToken
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(parent).access_token}')
        self.assertEqual(client.get('/api/home/').status_code, 403)
        self.assertIn(APIClient().get('/api/home/').status_code, (401, 403))

    def test_the_platform_admin_has_no_school_here(self):
        root = person('root@h.test', 'super_admin', None)
        self.assertEqual(self.home(root).status_code, 404)

    def test_a_teacher_gets_no_fee_or_approval_figures_and_a_student_gets_neither(self):
        body = self.home(self.teacher).json()
        self.assertNotIn('fees', body); self.assertNotIn('waiting', body)
        stu = self.home(self.pupil).json()
        self.assertNotIn('fees', stu); self.assertNotIn('waiting', stu)
