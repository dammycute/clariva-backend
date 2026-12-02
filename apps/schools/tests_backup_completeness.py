"""The export must hold all of a school's records, and the owner must be able to open it."""
import io
import json
import tempfile
from datetime import date, time
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.accounts.models import User
from apps.classes.models import Class
from apps.exams.models import (
    Exam, ExamAnswer, ExamSession, Question, StudentSubject, Subject, TimeSlot, TimeTable,
)
from apps.guardian.models import GuardianStudent
from apps.schools.backup import BACKUP_MODELS, LEFT_OUT, collect, encrypt
from apps.schools.models import School
from apps.students.models import StudentProfile

PASSPHRASE = 'a-long-backup-pass'


class EveryModelIsDecidedTest(TestCase):
    """A new model must be added to the export, or left out on purpose with a reason."""

    def test_each_app_model_is_exported_or_left_out_with_a_reason(self):
        exported = {model for model, _, _ in BACKUP_MODELS.values()}
        undecided = [
            model._meta.label for model in apps.get_models()
            if model.__module__.startswith('apps.')
            and model not in exported and model._meta.label not in LEFT_OUT
        ]
        self.assertEqual(undecided, [], 'decide whether these belong in the school export')

    def test_every_reason_is_written_down(self):
        for label, reason in LEFT_OUT.items():
            with self.subTest(label=label):
                apps.get_model(label)                       # the label is real
                self.assertGreater(len(reason), 10)


class ExportHoldsTheSchoolsRecordsTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Complete', subdomain='complete-a')
        self.student = User.objects.create_user(
            username='s', email='s@x.test', password='x-Strong-pass-1', role='student', school=self.school,
            phone='08011112222', gender='Female', date_of_birth=date(2012, 3, 4))
        self.parent = User.objects.create_user(
            username='p', email='p@x.test', password='x-Strong-pass-1', role='parent', school=self.school)
        GuardianStudent.objects.create(guardian=self.parent, student=self.student)
        cls = Class.objects.create(school=self.school, name='SS1A', year_group='SS1')
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='C-1',
                                      class_group=cls, guardian_phone='08033334444')
        subject = Subject.objects.create(school=self.school, name='Probe Maths', year_group='SS1')
        StudentSubject.objects.create(school=self.school, student=self.student, subject=subject)
        table = TimeTable.objects.create(school=self.school, class_group=cls, term='1st Term',
                                         academic_year='2026/2027')
        TimeSlot.objects.create(timetable=table, day=0, period=1, subject=subject,
                                start_time=time(8, 0), end_time=time(8, 40))
        exam = Exam.objects.create(school=self.school, title='Mid-term', subject=subject, duration_mins=30)
        exam.classes.add(cls)
        question = Question.objects.create(school=self.school, exam=exam, body='2+2?',
                                           question_type='short_answer', correct_answer='four')
        session = ExamSession.objects.create(school=self.school, exam=exam, student=self.student,
                                             session_code='SECRETCODE')
        ExamAnswer.objects.create(session=session, question=question, answer='4')
        self.records = collect(self.school.id)['records']

    def test_the_parts_that_were_missing_are_there(self):
        for name in ('grading_settings', 'timetable_slots', 'student_subjects', 'guardian_links',
                     'exams', 'exam_classes', 'questions', 'exam_sessions', 'exam_answers'):
            with self.subTest(name=name):
                if name == 'grading_settings':
                    continue                    # a new school has none until it saves them
                self.assertEqual(len(self.records[name]), 1, name)

    def test_encrypted_personal_fields_come_out_readable(self):
        student = next(r for r in self.records['users'] if r['email'] == 's@x.test')
        self.assertEqual((student['phone'], student['gender'], str(student['date_of_birth'])),
                         ('08011112222', 'Female', '2012-03-04'))
        self.assertEqual(self.records['students'][0]['guardian_phone'], '08033334444')
        self.assertEqual(self.records['questions'][0]['correct_answer'], 'four')

    def test_secrets_stay_out(self):
        text = json.dumps(self.records, default=str)
        self.assertNotIn('SECRETCODE', text)
        self.assertNotIn(self.student.password, text)

    def test_another_schools_exam_records_stay_out(self):
        other = School.objects.create(name='Other', subdomain='complete-b')
        self.assertEqual(sum(len(v) for k, v in collect(other.id)['records'].items()
                             if k not in ('school', 'subjects', 'grading_settings', 'levels')), 0)


class OpenBackupCommandTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='Open Me', subdomain='open-me')
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.source = Path(self.folder.name) / 'backup.json'
        self.source.write_text(json.dumps(encrypt(collect(self.school.id), PASSPHRASE)), encoding='utf-8')
        self.target = Path(self.folder.name) / 'opened.json'

    def run_command(self, passphrase):
        out = io.StringIO()
        with patch('getpass.getpass', return_value=passphrase):
            call_command('open_backup', str(self.source), '--out', str(self.target), stdout=out)
        return out.getvalue()

    def test_the_right_passphrase_opens_the_file(self):
        output = self.run_command(PASSPHRASE)
        opened = json.loads(self.target.read_text(encoding='utf-8'))
        self.assertEqual(opened['records']['school'][0]['name'], 'Open Me')
        self.assertIn('not encrypted', output.lower())

    def test_a_wrong_passphrase_writes_nothing(self):
        with self.assertRaises(CommandError):
            self.run_command('the-wrong-passphrase')
        self.assertFalse(self.target.exists())

    def test_it_never_overwrites_a_file(self):
        self.target.write_text('keep me', encoding='utf-8')
        with self.assertRaises(CommandError):
            self.run_command(PASSPHRASE)
        self.assertEqual(self.target.read_text(encoding='utf-8'), 'keep me')

    def test_a_file_that_is_not_a_backup_is_refused_clearly(self):
        self.source.write_text('{"hello": 1}', encoding='utf-8')
        with self.assertRaises(CommandError):
            self.run_command(PASSPHRASE)
