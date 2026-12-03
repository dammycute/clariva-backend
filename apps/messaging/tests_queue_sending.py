"""With the queue on, a message is checked and logged at once and delivered by the worker, with retries."""
import io
import json
from datetime import timedelta
from unittest import mock
from urllib.error import HTTPError

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.messaging import events, sms
from apps.messaging import send as sending
from apps.messaging.delivery import MAX_ATTEMPTS, TransientDeliveryError, deliver_email, is_transient
from apps.messaging.models import MessageLog
from apps.schools.models import School
from apps.students.models import StudentProfile

CODE = {'code': '123456', 'minutes': '10', 'first_name': 'Ada'}


def refused(code, message='no'):
    return HTTPError('https://api.resend.com/emails', code, 'x', {}, io.BytesIO(json.dumps({'message': message}).encode()))


class Base(TestCase):

    def setUp(self):
        cache.clear()
        sending.OUTBOX.clear()
        sms.SMS_OUTBOX.clear()
        self.school = School.objects.create(name='Queue College', subdomain='queue-college', status='active')


@override_settings(TASK_BACKEND='queue')
class QueuedEmailTest(Base):

    def test_the_call_returns_at_once_and_the_log_ends_as_sent(self):
        self.assertEqual(sending.send_message('A1', 'ada@gmail.com', CODE, school=self.school), 'queued')
        row = MessageLog.objects.get()
        self.assertEqual((row.status, row.attempts), ('sent', 1))             # the worker ran it (at once, under tests)
        self.assertEqual([m['to'] for m in sending.OUTBOX], ['ada@gmail.com'])

    def test_checks_still_happen_before_anything_is_queued(self):
        self.assertEqual(sending.send_message('A1', 'admin@queue-college.clarriva.com', CODE, school=self.school), 'skipped_address')
        self.assertEqual(MessageLog.objects.get().status, 'skipped')

    def test_a_repeat_while_it_waits_is_a_duplicate(self):
        MessageLog.objects.create(kind='A1', channel='email', to_masked='a***@gmail.com', status='queued', key='k1')
        self.assertEqual(sending.send_message('A1', 'ada@gmail.com', CODE, school=self.school, key='k1'), 'duplicate')

    def test_a_missing_value_is_still_a_programming_error(self):
        with self.assertRaises(sending.MessageError):
            sending.send_message('A1', 'ada@gmail.com', {'first_name': 'Ada'}, school=self.school)

    def test_the_default_still_sends_inside_the_request(self):
        with override_settings(TASK_BACKEND='thread'):
            self.assertEqual(sending.send_message('A1', 'ada@gmail.com', CODE, school=self.school), 'sent')


@override_settings(MESSAGING_BACKEND='resend', RESEND_API_KEY='key')
class RetryTest(Base):

    def logged(self):
        return MessageLog.objects.create(kind='A1', channel='email', to_masked='a***@gmail.com', status='queued')

    def run_delivery(self, log):
        deliver_email(str(log.pk), 'ada@gmail.com', 'Subject', 'text', '<p>html</p>', '', 'Clarriva', 'k')

    def test_what_may_pass_is_tried_again_and_what_will_not_is_not(self):
        for reason in ('http_503: down', 'http_429: slow down', 'timeouterror', 'urlerror'):
            self.assertTrue(is_transient(reason), reason)
        for reason in ('http_403: not verified', 'http_422: bad address', 'no_api_key', 'no_recipient'):
            self.assertFalse(is_transient(reason), reason)

    def test_a_provider_that_is_down_brings_the_message_back_until_the_third_try(self):
        log = self.logged()
        with mock.patch('apps.base.mail.urlopen', side_effect=refused(503, 'try later')):
            for attempt in range(1, MAX_ATTEMPTS):
                with self.assertRaises(TransientDeliveryError):
                    self.run_delivery(log)
                log.refresh_from_db()
                self.assertEqual((log.status, log.attempts), ('queued', attempt))
            self.run_delivery(log)                                      # the last try gives up quietly
        log.refresh_from_db()
        self.assertEqual((log.status, log.attempts), ('failed', MAX_ATTEMPTS))
        self.assertIn('http_503', log.reason)

    def test_a_refusal_is_final_at_once(self):
        log = self.logged()
        with mock.patch('apps.base.mail.urlopen', side_effect=refused(403, 'domain is not verified')):
            self.run_delivery(log)
        log.refresh_from_db()
        self.assertEqual((log.status, log.attempts), ('failed', 1))
        self.assertIn('not verified', log.reason)

    def test_a_message_that_went_is_never_sent_again(self):
        log = self.logged()
        log.status = 'sent'
        log.save()
        with mock.patch('apps.base.mail.urlopen') as call:
            self.run_delivery(log)
        call.assert_not_called()

    def test_it_recovers_after_one_bad_try(self):
        log = self.logged()
        ok = mock.MagicMock()
        with mock.patch('apps.base.mail.urlopen', side_effect=[refused(500), ok]):
            with self.assertRaises(TransientDeliveryError):
                self.run_delivery(log)
            self.run_delivery(log)
        log.refresh_from_db()
        self.assertEqual((log.status, log.attempts), ('sent', 2))


@override_settings(TASK_BACKEND='queue')
class QueuedTextAndEventsTest(Base):

    def test_a_text_is_queued_then_sent_and_counts_toward_the_daily_limit(self):
        self.assertEqual(sms.send_sms('code', '08031234567', 'Your code is 123456'), 'queued')
        self.assertEqual(len(sms.SMS_OUTBOX), 1)
        self.assertEqual(MessageLog.objects.get().status, 'sent')
        MessageLog.objects.create(kind='x', channel='sms', status='queued')
        self.assertEqual(sms.sent_today(), 2)

    def test_a_queued_message_counts_as_told_for_the_screens_that_say_emailed(self):
        owner = User.objects.create_user(username='o', email='owner@gmail.com', password='Zq7!trailing-Pass',
                                         role='school_admin', school=self.school, first_name='Ngozi')
        self.assertTrue(events.welcome(self.school, owner))
        self.assertTrue(events._told('queued'))


class AbsenceAlertTest(Base):

    def setUp(self):
        super().setUp()
        from apps.jobs import absence_alerts
        self.run_job = absence_alerts
        self.school.message_settings = {'school_life': True}
        self.school.save()
        self.today = timezone.localdate()
        self.student = User.objects.create_user(username='s1', email='s1@queue-college.clarriva.com', password='Zq7!trailing-Pass',
                                                role='student', school=self.school, first_name='Chi', last_name='Obi')
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='Q-1', guardian_email='mum@gmail.com')

    def mark(self, days_ago, status):
        Attendance.objects.create(school=self.school, student=self.student, date=self.today - timedelta(days=days_ago), status=status)

    def test_the_family_is_told_on_the_day_a_run_reaches_three(self):
        for days_ago in (2, 1, 0):
            self.mark(days_ago, 'absent')
        self.assertEqual(self.run_job(self.today), 1)
        self.assertEqual([m['to'] for m in sending.OUTBOX], ['mum@gmail.com'])
        self.assertEqual(self.run_job(self.today), 1)                 # the same day again: sent once (a duplicate is skipped)
        self.assertEqual(len(sending.OUTBOX), 1)

    def test_not_for_two_days_nor_four_nor_a_run_that_a_present_day_broke(self):
        self.mark(1, 'absent')
        self.mark(0, 'absent')
        self.assertEqual(self.run_job(self.today), 0)
        self.mark(2, 'absent')
        self.mark(3, 'absent')
        self.assertEqual(self.run_job(self.today), 0)                 # now four in a row: it was told on the third day
        Attendance.objects.filter(date=self.today - timedelta(days=1)).update(status='present')
        self.assertEqual(self.run_job(self.today), 0)
        self.assertEqual(sending.OUTBOX, [])

    def test_not_when_the_school_has_not_switched_these_messages_on(self):
        self.school.message_settings = {}
        self.school.save()
        for days_ago in (2, 1, 0):
            self.mark(days_ago, 'absent')
        self.assertEqual(self.run_job(self.today), 0)
        self.assertEqual(sending.OUTBOX, [])


class ScheduleTest(Base):

    def test_the_jobs_are_listed_once_and_left_alone_after_that(self):
        from django_q.models import Schedule
        from apps.jobs import SCHEDULES, ensure_schedules
        ensure_schedules()
        ensure_schedules()
        self.assertEqual(Schedule.objects.count(), len(SCHEDULES))
        Schedule.objects.filter(name='absence-alerts').update(repeats=0)         # paused from the admin
        ensure_schedules()
        self.assertEqual(Schedule.objects.get(name='absence-alerts').repeats, 0)

    def test_every_scheduled_function_exists(self):
        import importlib
        from apps.jobs import SCHEDULES
        for _, dotted, _ in SCHEDULES:
            module, name = dotted.rsplit('.', 1)
            self.assertTrue(callable(getattr(importlib.import_module(module), name)), dotted)

    def test_the_turn_of_the_day_moves_automatic_schools_only(self):
        from apps.jobs import follow_the_date
        auto = School.objects.create(name='Auto', subdomain='auto-sch', session_auto=True, current_academic_year='2020/2021', current_term='1st Term')
        manual = School.objects.create(name='Manual', subdomain='manual-sch', session_auto=False, current_academic_year='2020/2021', current_term='1st Term')
        self.assertEqual(follow_the_date(), 1)
        auto.refresh_from_db()
        manual.refresh_from_db()
        self.assertNotEqual(auto.current_academic_year, '2020/2021')
        self.assertEqual(manual.current_academic_year, '2020/2021')

    def test_old_failed_tasks_are_cleared_and_recent_ones_kept(self):
        from django_q.models import Failure
        from apps.jobs import purge_failed_tasks
        now = timezone.now()
        for name, age in (('old', 5), ('new', 0)):
            Failure.objects.create(id=f'task-{name}', name=name, func='x', started=now, stopped=now - timedelta(days=age), success=False, attempt_count=1)
        self.assertEqual(purge_failed_tasks(), 1)
        self.assertEqual(list(Failure.objects.values_list('name', flat=True)), ['new'])
