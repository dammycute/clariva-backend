"""The messages are sent when things happen, to the right people, once, and without ever undoing the work."""
import hashlib
import hmac
import json
from datetime import date, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.base.encryption import hash_value
from apps.billing.models import Payment
from apps.classes.models import Class
from apps.exams.models import ReportCard, Subject
from apps.grades.models import Grade
from apps.imports.models import ImportRecord
from apps.leads.models import DemoRequest
from apps.leads.notify import notify
from apps.messaging import events, sms, termii
from apps.messaging import send as sending
from apps.messaging.models import MessageLog, OptOut
from apps.schools.models import School
from apps.students.models import StudentProfile

PASSWORD = 'Strong-pass-123'


def make(email, role, school=None, **extra):
    return User.objects.create_user(username=email, email=email, password=PASSWORD, role=role, school=school, **extra)


def to_list():
    return [m['to'] for m in sending.OUTBOX]


class Base(TestCase):

    def setUp(self):
        cache.clear()
        sending.OUTBOX.clear()
        sms.SMS_OUTBOX.clear()
        self.school = School.objects.create(name='Queens College', subdomain='queens-ev', state='Oyo', school_type='Secondary',
                                            status='active', paid_blocks=1, access_until=timezone.localdate() + timedelta(days=40))
        self.owner = make('owner@gmail.com', 'school_admin', self.school, first_name='Ngozi')
        self.platform = make('root@clarriva.com', 'super_admin')
        self.api = APIClient()

    def as_user(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def pupil(self, email='stu@queens-ev.clarriva.com', guardian_email='mum@gmail.com', guardian_phone=''):
        user = make(email, 'student', self.school, first_name='Chi', last_name='Obi')
        StudentProfile.objects.create(user=user, school=self.school, admission_no=f'A-{User.objects.count()}',
                                      guardian_email=guardian_email or None, guardian_phone=guardian_phone or None)
        return user


class AccountMessagesTest(Base):

    def test_registering_welcomes_the_owner_asks_to_confirm_the_email_and_tells_the_team(self):
        with override_settings(PLATFORM_ALERT_EMAIL='team@clarriva.com'):
            res = self.api.post('/api/auth/onboard/', {
                'email': 'new@gmail.com', 'password': 'Brand-new-pass-91', 'first_name': 'Bola', 'last_name': 'Ade',
                'school_name': 'Sunrise School', 'school_subdomain': 'sunrise-ev', 'school_type': 'Primary',
                'school_students': 80, 'school_state': 'Oyo', 'phone': '08031234567'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        subjects = [m['subject'] for m in sending.OUTBOX if m['to'] == 'new@gmail.com']
        self.assertTrue(any('Welcome to Clarriva' in s for s in subjects), subjects)
        self.assertTrue(any('code' in s for s in subjects), subjects)
        self.assertTrue(any(m['to'] == 'team@clarriva.com' and 'New school' in m['subject'] for m in sending.OUTBOX))

    def test_a_failing_mail_system_does_not_stop_a_school_registering(self):
        with mock.patch('apps.messaging.send._deliver', side_effect=RuntimeError('down')):
            res = self.api.post('/api/auth/onboard/', {
                'email': 'new2@gmail.com', 'password': 'Brand-new-pass-91', 'first_name': 'Bola', 'last_name': 'Ade',
                'school_name': 'Sunrise Two', 'school_subdomain': 'sunrise-two', 'school_type': 'Primary',
                'school_students': 80, 'school_state': 'Oyo', 'phone': '08031234567'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(User.objects.filter(email='new2@gmail.com').exists())

    def test_changing_your_password_is_told_to_your_email(self):
        res = self.as_user(self.owner).post('/api/auth/change-password/', {
            'current_password': PASSWORD, 'new_password': 'Another-strong-pass-44'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('was changed', sending.OUTBOX[-1]['subject'])

    def test_a_new_platform_admin_gets_a_link_never_a_password(self):
        res = self.as_user(self.platform).post('/api/auth/admin/generate-login/', {
            'email': 'newadmin@clarriva.com', 'first_name': 'Dayo'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertNotIn('password', body)
        self.assertNotIn('link', body)                                   # it was emailed, so nothing to hand over
        mail = sending.OUTBOX[-1]
        self.assertEqual(mail['to'], 'newadmin@clarriva.com')
        self.assertIn('/set-password?token=', mail['text'])
        self.assertNotRegex(mail['text'].lower(), r'password:[ \t]*\S')
        self.assertFalse(User.objects.get(email='newadmin@clarriva.com').has_usable_password())

    def test_the_invitation_link_lets_the_new_admin_in(self):
        self.as_user(self.platform).post('/api/auth/admin/generate-login/', {'email': 'newadmin@clarriva.com'}, format='json')
        token = sending.OUTBOX[-1]['text'].split('token=')[1].split()[0]
        res = self.api.post('/api/auth/set-password/', {'token': token, 'password': 'Admin-own-pass-52'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        login = APIClient().post('/api/auth/login/', {'email': 'newadmin@clarriva.com', 'password': 'Admin-own-pass-52'}, format='json')
        self.assertEqual(login.status_code, 200)

    @override_settings(MESSAGING_BACKEND='resend', RESEND_API_KEY='')
    def test_when_the_email_cannot_go_out_the_link_is_shown_once_so_it_can_be_handed_over(self):
        res = self.as_user(self.platform).post('/api/auth/admin/generate-login/', {'email': 'late@clarriva.com'}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertFalse(res.json()['emailed'])
        self.assertIn('/set-password?token=', res.json()['link'])
        self.assertNotIn('password', res.json())

    def test_resetting_a_staff_password_tells_the_staff_member_but_not_a_made_up_address(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        res = self.as_user(self.owner).post(f'/api/staff/{teacher.pk}/create_account/', {}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        mail = sending.OUTBOX[-1]
        self.assertEqual(mail['to'], 'teacher@gmail.com')
        self.assertIn('reset by', mail['subject'])
        self.assertNotIn(res.json()['password'], mail['text'])           # the password is never in the mail
        sending.OUTBOX.clear()
        made_up = make('t2@queens-ev.clarriva.com', 'teacher', self.school)
        self.as_user(self.owner).post(f'/api/staff/{made_up.pk}/create_account/', {}, format='json')
        self.assertEqual(sending.OUTBOX, [])

    def test_the_platform_admin_resetting_an_owner_tells_the_owner(self):
        res = self.as_user(self.platform).post(f'/api/schools/{self.school.pk}/reset_owner_password/', {'email': 'owner@gmail.com'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('owner@gmail.com', to_list())

    def test_an_invitation_goes_to_a_real_address_only_and_is_refused_for_a_made_up_one(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        res = self.as_user(self.owner).post(f'/api/staff/{teacher.pk}/invite/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()['sent'])
        self.assertNotIn('link', res.json())
        self.assertIn('/set-password?token=', sending.OUTBOX[-1]['text'])
        made_up = make('t2@queens-ev.clarriva.com', 'teacher', self.school)
        self.assertEqual(self.as_user(self.owner).post(f'/api/staff/{made_up.pk}/invite/', {}, format='json').status_code, 400)

    def test_only_an_admin_of_the_same_school_can_invite(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school)
        other = make('o@gmail.com', 'teacher', self.school)
        self.assertEqual(self.as_user(other).post(f'/api/staff/{teacher.pk}/invite/', {}, format='json').status_code, 403)
        stranger_school = School.objects.create(name='Other', subdomain='other-ev')
        stranger = make('s@gmail.com', 'school_admin', stranger_school)
        self.assertEqual(self.as_user(stranger).post(f'/api/staff/{teacher.pk}/invite/', {}, format='json').status_code, 404)

    def test_switching_a_staff_account_off_or_on_tells_them_once(self):
        from apps.accounts.access_status import set_access
        teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        set_access(teacher, False)
        self.assertIn('switched off', sending.OUTBOX[-1]['subject'])
        set_access(teacher, True)
        self.assertIn('switched on', sending.OUTBOX[-1]['subject'])
        count = len(sending.OUTBOX)
        set_access(teacher, True)                                         # nothing changed: nothing sent
        self.assertEqual(len(sending.OUTBOX), count)

    def test_a_student_being_switched_off_is_not_emailed(self):
        from apps.accounts.access_status import set_access
        set_access(self.pupil(), False)
        self.assertEqual(sending.OUTBOX, [])


class SchoolAndBillingMessagesTest(Base):

    def payment(self, **extra):
        defaults = dict(school=self.school, reference='CLV-777', provider='paystack', kind='new', status='paid', amount=4500000,
                        blocks_after=2, students_at_payment=90, academic_year='2026/2027', term='2nd Term',
                        covers_from=date(2027, 1, 5), access_until=date(2027, 4, 1), paid_at=timezone.now())
        defaults.update(extra)
        return Payment.objects.create(**defaults)

    def test_a_payment_sends_the_receipt_to_the_billing_admins_once_and_tells_the_team(self):
        with override_settings(PLATFORM_ALERT_EMAIL='team@clarriva.com'):
            payment = self.payment()
            self.assertTrue(events.payment_received(payment))
            self.assertTrue(events.payment_received(payment))             # a repeat
        receipts = [m for m in sending.OUTBOX if m['to'] == 'owner@gmail.com']
        self.assertEqual(len(receipts), 1)
        self.assertIn('₦45,000', receipts[0]['subject'])
        self.assertIn('CLV-777', receipts[0]['text'])
        self.assertIn('110', receipts[0]['text'])
        self.assertEqual(len([m for m in sending.OUTBOX if m['to'] == 'team@clarriva.com']), 1)

    def test_the_billing_page_view_still_works_after_a_payment_is_confirmed(self):
        from apps.billing.emails import send_receipt
        self.assertTrue(send_receipt(self.payment()))

    def test_every_school_admin_with_a_real_email_gets_billing_mail_but_a_made_up_one_does_not(self):
        make('second@gmail.com', 'school_admin', self.school)
        make('madeup@queens-ev.clarriva.com', 'school_admin', self.school)
        events.access_restored(self.school)
        self.assertEqual(sorted(to_list()), ['owner@gmail.com', 'second@gmail.com'])

    def test_reminders_use_the_new_layout_and_are_not_repeated_the_same_day(self):
        from apps.billing.emails import send_reminder
        self.assertTrue(send_reminder(self.school, 'renewal', 7))
        self.assertIn('7 days', sending.OUTBOX[-1]['subject'])
        self.assertTrue(send_reminder(self.school, 'renewal', 7))
        self.assertEqual(len(sending.OUTBOX), 1)
        send_reminder(self.school, 'started', 0)
        self.assertIn('has resumed', sending.OUTBOX[-1]['subject'])
        send_reminder(self.school, 'grace', 7)
        self.assertIn('left to pay', sending.OUTBOX[-1]['subject'])

    def test_the_daily_job_tells_a_lapsed_school_once_for_that_lapse(self):
        from apps.billing import reminders
        School.objects.filter(pk=self.school.pk).update(access_until=timezone.localdate() - timedelta(days=90))
        reminders.run()
        reminders.run()
        limited = [m for m in sending.OUTBOX if 'limited until' in m['subject']]
        self.assertEqual(len(limited), 1)

    def test_a_failed_payment_is_told_to_the_billing_admins(self):
        events.payment_failed(self.school, 'CLV-FAIL')
        self.assertIn('did not go through', sending.OUTBOX[-1]['subject'])
        self.assertIn('CLV-FAIL', sending.OUTBOX[-1]['text'])

    def test_paying_after_the_window_closed_says_the_school_is_open_again(self):
        School.objects.filter(pk=self.school.pk).update(access_until=timezone.localdate() - timedelta(days=90))
        events.access_restored(School.objects.get(pk=self.school.pk))
        self.assertIn('is open again', sending.OUTBOX[-1]['subject'])

    def test_a_platform_manual_grant_tells_the_school_the_cover_changed(self):
        from apps.billing.services import apply_manual_payment
        apply_manual_payment(self.school, 2, '2026/2027', '2nd Term', date(2027, 4, 1), date(2027, 1, 5), 0, 'grant', 'Two blocks added', self.platform)
        self.assertTrue(any('cover' in m['subject'] for m in sending.OUTBOX))

    def test_a_platform_correction_is_a_correction_not_a_cover_change(self):
        from apps.billing.services import apply_manual_payment
        apply_manual_payment(self.school, 2, '2026/2027', '2nd Term', date(2027, 4, 1), date(2027, 1, 5), 0, 'refund', 'Paid twice', self.platform)
        self.assertTrue(any('correction' in m['subject'] for m in sending.OUTBOX))

    def test_suspending_and_restoring_a_school_tells_its_owner(self):
        client = self.as_user(self.platform)
        client.patch(f'/api/schools/{self.school.pk}/', {'status': 'suspended'}, format='json')
        self.assertIn('was suspended', sending.OUTBOX[-1]['subject'])
        client.patch(f'/api/schools/{self.school.pk}/', {'status': 'active'}, format='json')
        self.assertIn('is restored', sending.OUTBOX[-1]['subject'])
        count = len(sending.OUTBOX)
        client.patch(f'/api/schools/{self.school.pk}/', {'name': 'Queens College Renamed'}, format='json')
        self.assertEqual(len(sending.OUTBOX), count)

    def test_a_backup_download_tells_the_owner(self):
        res = self.as_user(self.owner).post('/api/schools/backup/', {'passphrase': 'a-long-backup-pass'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('backup of Queens College', sending.OUTBOX[-1]['subject'])

    def test_student_places_running_low_are_flagged_when_a_student_is_added(self):
        with mock.patch('apps.billing.services.capacity', return_value={'limit': 60, 'students': 58, 'remaining': 2}):
            self.pupil()
        self.assertTrue(any('student places left' in m['subject'] for m in sending.OUTBOX), to_list())

    def test_full_places_have_their_own_message(self):
        events.places_warning(self.school, 60, 60)
        self.assertIn('no student places left', sending.OUTBOX[-1]['subject'])

    def test_plenty_of_places_say_nothing(self):
        with mock.patch('apps.billing.services.capacity', return_value={'limit': 110, 'students': 5, 'remaining': 105}):
            self.pupil()
        self.assertEqual(sending.OUTBOX, [])

    def test_a_big_import_finishing_tells_whoever_started_it(self):
        record = ImportRecord.objects.create(school=self.school, created_by=self.owner, kind='students', status='done',
                                             total=120, created_count=118, failed_count=2)
        self.assertTrue(events.import_finished(record))
        self.assertIn('118 added', sending.OUTBOX[-1]['subject'])
        self.assertIn('stopped with some people not added', sending.OUTBOX[-1]['text'])


class FamilyAndSchoolLifeTest(Base):

    def cards(self, student, released=False):
        return ReportCard.objects.create(school=self.school, student=student, term='1st Term', academic_year='2026/2027', grades=[],
                                         is_released=released)

    def test_releasing_a_report_card_emails_the_family_only_when_the_school_turned_it_on(self):
        student = self.pupil()
        card = self.cards(student)
        self.as_user(self.owner).post(f'/api/results/report-cards/{card.pk}/release/', {}, format='json')
        self.assertEqual(sending.OUTBOX, [])                                  # off until the school switches it on
        self.school.message_settings = {'school_life': True}
        self.school.save()
        card2 = self.cards(self.pupil(email='stu2@queens-ev.clarriva.com', guardian_email='dad@gmail.com'))
        self.as_user(self.owner).post(f'/api/results/report-cards/{card2.pk}/release/', {}, format='json')
        mail = sending.OUTBOX[-1]
        self.assertEqual(mail['to'], 'dad@gmail.com')
        self.assertIn('Report cards are ready', mail['subject'])

    def test_no_mark_or_report_detail_is_ever_in_the_mail(self):
        self.school.message_settings = {'school_life': True}
        self.school.save()
        student = self.pupil()
        card = ReportCard.objects.create(school=self.school, student=student, term='1st Term', academic_year='2026/2027',
                                         grades=[{'subject': 'Maths', 'total': 87, 'grade': 'A1'}], total_score=87, average=87)
        self.as_user(self.owner).post(f'/api/results/report-cards/{card.pk}/release/', {}, format='json')
        # The unsubscribe link holds a random token, which can contain any two digits; only the message is checked.
        text = sending.OUTBOX[-1]['text'].split('To stop this kind of email')[0]
        for secret in ('87', 'A1', 'Maths'):
            self.assertNotIn(secret, text)

    def test_releasing_a_whole_class_tells_every_family_with_a_real_address(self):
        self.school.message_settings = {'school_life': True}
        self.school.save()
        klass = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        for n in range(3):
            student = self.pupil(email=f's{n}@queens-ev.clarriva.com', guardian_email=f'parent{n}@gmail.com' if n < 2 else 'x@queens-ev.clarriva.com')
            StudentProfile.objects.filter(user=student).update(class_group=klass)
            self.cards(student)
        res = self.as_user(self.owner).post('/api/results/report-cards/release_class/', {
            'class_id': str(klass.pk), 'term': '1st Term', 'academic_year': '2026/2027'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(sorted(to_list()), ['parent0@gmail.com', 'parent1@gmail.com'])

    def test_a_family_that_stopped_this_kind_of_mail_is_left_alone(self):
        self.school.message_settings = {'school_life': True}
        self.school.save()
        OptOut.objects.create(address_hash=hash_value('mum@gmail.com'), category='school_life')
        events.report_cards_released(self.school, '1st Term', '2026/2027', [self.pupil()])
        self.assertEqual(sending.OUTBOX, [])

    def test_a_short_text_goes_only_when_the_school_turned_on_both_texts_and_this_kind(self):
        student = self.pupil(guardian_email='', guardian_phone='08031234567')
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        self.assertEqual(sms.SMS_OUTBOX, [])
        self.school.message_settings = {'school_life': True}
        self.school.save()
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        self.assertEqual(sms.SMS_OUTBOX, [])                                  # texts themselves still off
        self.school.message_settings = {'school_life': True, 'sms': True}
        self.school.save()
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        self.assertEqual(len(sms.SMS_OUTBOX), 1)
        text = sms.SMS_OUTBOX[0]['text']
        self.assertIn('Queens College', text)
        self.assertNotIn('http', text)
        self.assertLess(len(text), 160)

    def test_a_text_is_never_sent_twice_for_the_same_event(self):
        self.school.message_settings = {'school_life': True, 'sms': True}
        self.school.save()
        student = self.pupil(guardian_email='', guardian_phone='08031234567')
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        self.assertEqual(len(sms.SMS_OUTBOX), 1)

    def test_a_fee_payment_receipt_goes_to_the_family_and_carries_no_link_in_the_text(self):
        self.school.message_settings = {'sms': True}
        self.school.save()
        student = self.pupil(guardian_phone='08031234567')
        events.payment_recorded(self.school, student, 15000, 5000, 'pay-1')
        self.assertEqual(sending.OUTBOX[-1]['to'], 'mum@gmail.com')
        self.assertIn('₦15,000', sending.OUTBOX[-1]['subject'])
        self.assertEqual(len(sms.SMS_OUTBOX), 1)
        self.assertIn('₦5,000', sms.SMS_OUTBOX[0]['text'])
        self.assertNotIn('http', sms.SMS_OUTBOX[0]['text'])

    def test_fee_reminders_and_new_bills_stay_off_until_the_bursar_turns_them_on(self):
        student = self.pupil()
        events.fee_reminder(self.school, student, 5000, '12 Jan 2027')
        events.fee_bill(self.school, student, 'Tuition', 45000, '12 Jan 2027')
        self.assertEqual(sending.OUTBOX, [])
        self.school.message_settings = {'fees': True}
        self.school.save()
        events.fee_reminder(self.school, student, 5000, '12 Jan 2027')
        self.assertEqual(len(sending.OUTBOX), 1)

    def test_a_reversed_payment_is_told_to_the_family(self):
        events.payment_reversed(self.school, self.pupil(), 15000, 20000, 'rev-1')
        self.assertIn('corrected', sending.OUTBOX[-1]['subject'])

    def test_marks_sent_back_are_told_to_the_teacher_of_that_class(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        principal = make('principal@gmail.com', 'principal', self.school)
        klass = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        subject = Subject.objects.create(school=self.school, name='Probe Maths', year_group='JSS1', teacher=teacher)
        student = self.pupil()
        StudentProfile.objects.filter(user=student).update(class_group=klass)
        Grade.objects.create(school=self.school, student=student, subject=subject, term='1st Term', academic_year='2026/2027',
                             ca1=5, results_status='submitted')
        res = self.as_user(principal).post('/api/grades/reject_class/', {
            'class_id': str(klass.pk), 'subject_id': str(subject.pk), 'term': '1st Term', 'academic_year': '2026/2027',
            'note': 'Exam mark looks wrong'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        mail = [m for m in sending.OUTBOX if m['to'] == 'teacher@gmail.com'][-1]
        self.assertIn('sent back', mail['subject'])
        self.assertIn('Exam mark looks wrong', mail['text'])

    def test_reopened_marks_are_told_to_the_teacher_with_the_reason(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school)
        klass = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        subject = Subject.objects.create(school=self.school, name='Probe Maths', year_group='JSS1', teacher=teacher)
        student = self.pupil()
        StudentProfile.objects.filter(user=student).update(class_group=klass)
        Grade.objects.create(school=self.school, student=student, subject=subject, term='1st Term', academic_year='2026/2027',
                             ca1=5, results_status='approved')
        res = self.as_user(self.owner).post('/api/grades/reopen_class/', {
            'class_id': str(klass.pk), 'subject_id': str(subject.pk), 'term': '1st Term', 'academic_year': '2026/2027',
            'reason': 'A mark was typed wrongly'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        mail = [m for m in sending.OUTBOX if m['to'] == 'teacher@gmail.com'][-1]
        self.assertIn('reopened', mail['subject'])
        self.assertIn('A mark was typed wrongly', mail['text'])

    def test_all_the_other_school_life_messages_can_be_sent(self):
        student = self.pupil()
        self.school.message_settings = {'school_life': True}
        self.school.save()
        events.announcement(self.school, 'Mid-term break', 'School closes at noon on Friday.', [student])
        events.results_released(self.school, 'Maths test', [student])
        events.exam_changed(self.school, 'Maths test', 'scheduled', '12 Jan 2027, 9am', 30, [student])
        events.repeated_absence(self.school, student, 3)
        subjects = [m['subject'] for m in sending.OUTBOX]
        self.assertEqual(len(subjects), 4, subjects)
        events.marks_waiting(self.school, ['principal@gmail.com'], 4)
        self.assertIn('4 sets of marks', sending.OUTBOX[-1]['subject'])

    def test_a_message_for_a_family_never_goes_to_a_made_up_address(self):
        student = self.pupil(guardian_email='parent.q1@queens-ev.clarriva.com')
        self.school.message_settings = {'school_life': True}
        self.school.save()
        events.report_cards_released(self.school, '1st Term', '2026/2027', [student])
        self.assertEqual(sending.OUTBOX, [])


class SetupSalesAndPlatformMessagesTest(Base):

    def lead(self, email='ngozi@example.com'):
        return DemoRequest.objects.create(name='Ngozi Eze', school_name='Greenfield School', role='principal', phone='08031234567',
                                          email=email, students=120, message='We want a demo.')

    @override_settings(DEMO_NOTIFY_EMAIL='sales@clarriva.com')
    def test_a_demo_request_tells_sales_with_a_reply_to_the_enquirer_and_thanks_the_enquirer(self):
        notify(self.lead())
        sales = [m for m in sending.OUTBOX if m['to'] == 'sales@clarriva.com'][0]
        self.assertEqual(sales['reply_to'], 'ngozi@example.com')
        self.assertIn('Greenfield School', sales['subject'])
        self.assertIn('0803 123 4567', sales['text'].replace('08031234567', '0803 123 4567'))
        thanks = [m for m in sending.OUTBOX if m['to'] == 'ngozi@example.com'][0]
        self.assertIn('We got your Clarriva demo request', thanks['subject'])

    @override_settings(DEMO_NOTIFY_EMAIL='sales@clarriva.com')
    def test_the_thank_you_is_not_sent_when_there_is_no_real_email(self):
        notify(self.lead(email=''))
        self.assertEqual(to_list(), ['sales@clarriva.com'])

    @override_settings(DEMO_NOTIFY_EMAIL='sales@clarriva.com')
    def test_a_thank_you_cannot_be_used_to_send_mail_to_a_made_up_address_or_twice(self):
        lead = self.lead(email='x@queens-ev.clarriva.com')
        notify(lead)
        self.assertEqual(to_list(), ['sales@clarriva.com'])
        events.demo_request(lead, ['sales@clarriva.com'])
        self.assertEqual(to_list(), ['sales@clarriva.com'])

    def test_a_support_request_goes_to_the_team_and_the_sender(self):
        with override_settings(PLATFORM_ALERT_EMAIL='team@clarriva.com'):
            events.support_request('Bola Ade', 'bola@gmail.com', 'I cannot see my class list.')
        self.assertIn('team@clarriva.com', to_list())
        self.assertIn('bola@gmail.com', to_list())

    def test_a_platform_alert_reaches_the_team_once_a_day(self):
        with override_settings(PLATFORM_ALERT_EMAIL='team@clarriva.com'):
            events.platform_alert('Email sending', 'Resend refused the key.')
            events.platform_alert('Email sending', 'Resend refused the key.')
        self.assertEqual(to_list(), ['team@clarriva.com'])

    def test_a_setup_nudge_and_an_unpaid_nudge_go_to_the_owner(self):
        events.setup_nudge(self.school, 4, 10, 'Create your classes')
        events.unpaid_nudge(self.school)
        self.assertEqual(to_list(), ['owner@gmail.com', 'owner@gmail.com'])
        self.assertIn('4 of 10', sending.OUTBOX[0]['text'])

    def test_the_account_messages_that_wait_for_a_feature_can_be_sent(self):
        teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        events.role_changed(teacher, self.owner, 'Principal')
        events.failed_signins(teacher, 9)
        events.invitations_summary(self.school, ['Ada Obi', 'Bayo Eze'])
        events.next_term_open(self.school, '3rd Term', '2026/2027')
        subjects = [m['subject'] for m in sending.OUTBOX]
        self.assertEqual(len(subjects), 4, subjects)

    def test_staff_mail_that_is_optional_can_be_stopped_by_the_person(self):
        principal = make('principal@gmail.com', 'principal', self.school)
        events.marks_waiting(self.school, [principal.email], 2)
        OptOut.objects.create(address_hash=hash_value('principal@gmail.com'), category='school_life')
        count = len(sending.OUTBOX)
        events.marks_waiting(self.school, [principal.email], 3)
        self.assertEqual(len(sending.OUTBOX), count)


class TermiiAndWebhookTest(Base):

    def post(self, body, signature=None, secret='shh-secret'):
        raw = json.dumps(body).encode()
        header = signature if signature is not None else hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
        return APIClient().generic('POST', '/api/messaging/termii/webhook/', raw, content_type='application/json',
                                   HTTP_X_TERMII_SIGNATURE=header)

    @override_settings(TERMII_WEBHOOK_SECRET='shh-secret')
    def test_a_signed_delivery_report_marks_the_text_delivered_and_a_repeat_changes_nothing(self):
        row = MessageLog.objects.create(kind='code', channel='sms', status='sent', provider_id='msg-1')
        self.assertEqual(self.post({'message_id': 'msg-1', 'status': 'DELIVERED'}).status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.status, 'delivered')
        self.post({'message_id': 'msg-1', 'status': 'FAILED'})              # a late, contradicting report
        row.refresh_from_db()
        self.assertEqual(row.status, 'delivered')

    @override_settings(TERMII_WEBHOOK_SECRET='shh-secret')
    def test_a_failed_report_is_recorded(self):
        row = MessageLog.objects.create(kind='code', channel='sms', status='sent', provider_id='msg-2')
        self.post({'message_id': 'msg-2', 'status': 'failed'})
        row.refresh_from_db()
        self.assertEqual((row.status, row.reason), ('bounced', 'failed'))

    @override_settings(TERMII_WEBHOOK_SECRET='shh-secret')
    def test_a_report_with_a_wrong_or_missing_signature_is_refused_and_changes_nothing(self):
        row = MessageLog.objects.create(kind='code', channel='sms', status='sent', provider_id='msg-3')
        self.assertEqual(self.post({'message_id': 'msg-3', 'status': 'DELIVERED'}, signature='deadbeef').status_code, 403)
        self.assertEqual(self.post({'message_id': 'msg-3', 'status': 'DELIVERED'}, secret='another-secret').status_code, 403)
        unsigned = APIClient().post('/api/messaging/termii/webhook/', {'message_id': 'msg-3', 'status': 'DELIVERED'}, format='json')
        self.assertEqual(unsigned.status_code, 403)
        row.refresh_from_db()
        self.assertEqual(row.status, 'sent')

    @override_settings(TERMII_WEBHOOK_SECRET='')
    def test_with_no_secret_set_no_report_is_ever_believed(self):
        MessageLog.objects.create(kind='code', channel='sms', status='sent', provider_id='msg-4')
        self.assertEqual(self.post({'message_id': 'msg-4', 'status': 'DELIVERED'}, secret='').status_code, 403)

    @override_settings(TERMII_WEBHOOK_SECRET='shh-secret')
    def test_an_unknown_message_id_is_accepted_quietly(self):
        self.assertEqual(self.post({'message_id': 'nobody', 'status': 'DELIVERED'}).status_code, 200)

    @override_settings(MESSAGING_BACKEND='resend', TERMII_API_KEY='key-123', TERMII_SENDER_ID='Clarriva', TERMII_CHANNEL='dnd')
    def test_a_code_text_goes_by_the_dnd_route_with_the_right_sender_and_nothing_else_leaks(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = b'{"code": "ok", "message_id": "m-9"}'
        with mock.patch('apps.messaging.termii.urlopen', return_value=fake) as call:
            self.assertEqual(sms.send_code_sms('08031234567', '123456'), 'sent')
        request = call.call_args[0][0]
        body = json.loads(request.data)
        self.assertEqual((body['channel'], body['from'], body['to'], body['type']), ('dnd', 'Clarriva', '2348031234567', 'plain'))
        self.assertIn('123456', body['sms'])
        self.assertTrue(request.full_url.endswith('/api/sms/send'))
        row = MessageLog.objects.get(channel='sms')
        self.assertEqual((row.status, row.provider_id), ('sent', 'm-9'))
        self.assertNotIn('123456', str(row.__dict__))

    @override_settings(MESSAGING_BACKEND='resend', TERMII_API_KEY='key-123', TERMII_SENDER_ID='Clarriva')
    def test_a_termii_outage_is_a_failed_text_not_an_error(self):
        with mock.patch('apps.messaging.termii.urlopen', side_effect=OSError('down')):
            self.assertEqual(sms.send_code_sms('08031234567', '123456'), 'failed')
        self.assertEqual(MessageLog.objects.get(channel='sms').status, 'failed')

    @override_settings(MESSAGING_BACKEND='resend', TERMII_API_KEY='', TERMII_SENDER_ID='')
    def test_nothing_is_sent_when_termii_is_not_set_up(self):
        self.assertFalse(termii.configured())
        self.assertEqual(sms.send_code_sms('08031234567', '123456'), 'skipped_not_configured')

    def test_a_number_that_cannot_get_a_text_is_skipped(self):
        self.assertEqual(sms.send_code_sms('12345', '123456'), 'skipped_number')

    def test_the_unsubscribe_link_stops_that_kind_of_mail_for_that_address_only(self):
        self.school.message_settings = {'school_life': True}
        self.school.save()
        events.report_cards_released(self.school, '1st Term', '2026/2027', [self.pupil()])
        token = sending.OUTBOX[-1]['text'].split('token=')[1].split()[0]
        res = APIClient().post('/api/messaging/unsubscribe/', {'token': token}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        sending.OUTBOX.clear()
        events.report_cards_released(self.school, '2nd Term', '2026/2027', [self.pupil(email='b@queens-ev.clarriva.com')])
        self.assertEqual(sending.OUTBOX, [])
        other = self.pupil(email='c@queens-ev.clarriva.com', guardian_email='someone-else@gmail.com')
        events.report_cards_released(self.school, '2nd Term', '2026/2027', [other])
        self.assertEqual(to_list(), ['someone-else@gmail.com'])

    def test_a_tampered_unsubscribe_link_does_nothing(self):
        res = APIClient().post('/api/messaging/unsubscribe/', {'token': 'not-a-real-token'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertFalse(OptOut.objects.exists())


class MessageSwitchesTest(Base):

    def test_a_school_admin_can_switch_family_mail_and_texts_on_and_only_those(self):
        res = self.as_user(self.owner).patch(f'/api/schools/{self.school.pk}/', {
            'message_settings': {'school_life': True, 'sms': True, 'evil': True}}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.school.refresh_from_db()
        self.assertEqual(self.school.message_settings, {'school_life': True, 'sms': True})

    def test_a_teacher_cannot_change_them(self):
        teacher = make('t@gmail.com', 'teacher', self.school)
        res = self.as_user(teacher).patch(f'/api/schools/{self.school.pk}/', {'message_settings': {'fees': True}}, format='json')
        self.assertIn(res.status_code, (403, 404))
        self.school.refresh_from_db()
        self.assertEqual(self.school.message_settings, {})


class VerifiedFlagsTest(Base):

    def test_me_says_whether_the_phone_and_email_are_confirmed_and_they_cannot_be_set_by_hand(self):
        client = self.as_user(self.owner)
        me = client.get('/api/auth/me/').json()
        self.assertEqual((me['phone_verified'], me['email_verified']), (False, False))
        client.patch('/api/auth/me/', {'phone_verified': True, 'email_verified': True}, format='json')
        me = client.get('/api/auth/me/').json()
        self.assertEqual((me['phone_verified'], me['email_verified']), (False, False))
