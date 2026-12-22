"""Closing rules (the highest-risk behaviour: students must never lose an exam because a window was closed)."""
import json
import os
import tempfile
from datetime import timedelta
from unittest import TestCase

from django.test import override_settings
from django.utils import timezone

from apps.exams.models import Exam
from apps.hub.models import HubPack
from apps.hub.tests_unlock import OpenExamBase

from hub_desktop import closing


class CloseButton(TestCase):
    def test_nothing_running_means_close_quits(self):
        self.assertEqual(closing.on_close(exam_running=False, told=False), 'quit')
        self.assertEqual(closing.on_close(exam_running=False, told=True), 'quit')

    def test_exam_running_never_quits(self):
        self.assertNotEqual(closing.on_close(exam_running=True, told=False), 'quit')
        self.assertNotEqual(closing.on_close(exam_running=True, told=True), 'quit')

    def test_first_close_during_an_exam_hides_and_explains_once(self):
        self.assertEqual(closing.on_close(exam_running=True, told=False), 'hide_and_tell')
        self.assertEqual(closing.on_close(exam_running=True, told=True), 'hide')

    def test_if_we_cannot_tell_whether_an_exam_is_running_we_keep_running(self):
        self.assertEqual(closing.on_close(exam_running=None, told=True), 'hide')


class StopFromTheTray(TestCase):
    def test_refused_while_an_exam_is_running_and_says_why(self):
        decision = closing.on_stop(exam_running=True)
        self.assertEqual(decision.action, 'refuse')
        self.assertIn('exam', decision.message.lower())

    def test_allowed_when_nothing_is_running(self):
        self.assertEqual(closing.on_stop(exam_running=False).action, 'stop')

    def test_refused_when_we_cannot_tell(self):
        self.assertEqual(closing.on_stop(exam_running=None).action, 'refuse')


class Prefs(TestCase):
    def test_told_flag_is_remembered_and_defaults_to_false(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(closing.load_prefs(d)['told_about_tray'])
            closing.save_prefs(d, {'told_about_tray': True})
            self.assertTrue(closing.load_prefs(d)['told_about_tray'])

    def test_a_damaged_prefs_file_is_ignored_not_fatal(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'app-settings.json'), 'w') as f:
                f.write('{not json')
            self.assertFalse(closing.load_prefs(d)['told_about_tray'])


@override_settings(HUB_MODE=True)
class ExamRunning(OpenExamBase):
    def test_not_running_until_the_exam_is_opened(self):
        self.assertFalse(closing.exam_is_running())

    def test_running_once_opened_and_not_after_it_is_closed(self):
        self.get_pass()
        self.assertTrue(closing.exam_is_running())
        Exam.objects.filter(pk=self.exam_id).update(status='closed')
        self.assertFalse(closing.exam_is_running())

    def test_an_exam_left_open_long_after_it_ended_does_not_keep_the_hub_from_quitting(self):
        self.get_pass()
        HubPack.objects.filter(exam_id=self.exam_id).update(end_time=timezone.now() - timedelta(hours=3))
        self.assertFalse(closing.exam_is_running())

    def test_an_exam_that_just_ended_still_counts(self):
        self.get_pass()
        HubPack.objects.filter(exam_id=self.exam_id).update(end_time=timezone.now() - timedelta(minutes=10))
        self.assertTrue(closing.exam_is_running())

    def test_a_database_problem_means_unknown_not_false(self):
        from unittest import mock
        with mock.patch('hub_desktop.closing._running_query', side_effect=RuntimeError('db')):
            self.assertIsNone(closing.exam_is_running())
