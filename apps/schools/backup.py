"""A safe, encrypted school export.

The old Backup button was empty and, if fixed by field name alone, would have
exported password hashes. This module exports an explicit allow-list of fields,
never passwords, tokens, payment references or platform billing, and encrypts the
whole file with a passphrase the admin chooses.

Restore is deliberately not here. It is switched off for every role until it gets
its own approved design and a practice run into an empty database.
"""
import base64
import hashlib
import json
import os

from cryptography.fernet import Fernet
from django.core.serializers.json import DjangoJSONEncoder

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class, Level, SubjectGroup, TeachingAssignment
from apps.comms.models import Announcement
from apps.exams.models import (
    Exam, ExamAnswer, ExamSession, Question, ReportCard, StudentSubject, Subject, SubjectGrading, TimeSlot,
    TimeTable,
)
from apps.fees.models import FeeInvoice, FeeInvoiceItem, FeeItem, FeePayment
from apps.grades.models import Grade
from apps.guardian.models import GuardianStudent
from apps.schools.models import GradingConfig, School, SectionGrading
from apps.staff.models import StaffProfile, TeacherProfile
from apps.students.models import PromotionBatch, StudentProfile
from apps.liveclass.models import LiveClass, LiveClassAttendance
from apps.practice.models import BankQuestion, PracticeAnswer, PracticeAttempt

FORMAT = 'clarriva-backup'
VERSION = '2.0'
KDF_ITERATIONS = 390_000
MIN_PASSPHRASE = 12

# model -> (model class, fields that may be exported, filter for this school)
# Anything not named here is left out on purpose. In particular: User.password,
# is_superuser, is_staff, FeeInvoice.payment_ref, School.proprietor_phone and every
# platform billing field.
BACKUP_MODELS = {
    'school': (School, [
        'id', 'name', 'subdomain', 'logo_url', 'accent_color', 'address', 'lga', 'state',
        'school_type', 'current_term', 'current_academic_year', 'declared_students',
        'created_at', 'updated_at',
    ], 'id'),
    'users': (User, [
        'id', 'email', 'username', 'first_name', 'last_name', 'role', 'is_active',
        'school', 'date_joined', 'phone', 'gender', 'date_of_birth', 'state_of_origin',
        'lga_of_origin',
    ], 'school_id'),
    'grading_settings': (GradingConfig, ['id', 'components', 'grade_boundaries'], 'school_id'),
    'section_grading': (SectionGrading, ['id', 'section', 'components', 'grade_boundaries'], 'school_id'),
    'subject_grading': (SubjectGrading, ['id', 'subject', 'components', 'updated_at'], 'school_id'),
    'guardian_links': (GuardianStudent, ['id', 'guardian', 'student', 'created_at'], 'student__school_id'),
    'student_subjects': (StudentSubject, [
        'id', 'student', 'subject', 'academic_year', 'created_at',
    ], 'school_id'),
    'timetable_slots': (TimeSlot, [
        'id', 'timetable', 'day', 'period', 'start_time', 'end_time', 'subject', 'teacher', 'room',
    ], 'timetable__school_id'),
    'exams': (Exam, [
        'id', 'title', 'subject', 'class_group', 'duration_mins', 'pass_mark', 'question_count',
        'instructions', 'start_time', 'end_time', 'status', 'component', 'term', 'academic_year',
        'shuffle_questions', 'shuffle_options', 'time_limit_enforced', 'release_mode',
        'results_released', 'results_released_at', 'closed_at', 'created_at',
    ], 'school_id'),
    'exam_classes': (Exam.classes.through, ['exam', 'class'], 'exam__school_id'),
    # Answer keys are part of the school's records. Only a school or platform admin gets this
    # file, and it is encrypted.
    'questions': (Question, [
        'id', 'exam', 'body', 'image_url', 'question_type', 'options', 'correct_answer',
        'accepted_answers', 'topic', 'difficulty', 'mark', 'order', 'created_at',
    ], 'school_id'),
    # session_code and device_info are left out on purpose.
    'exam_sessions': (ExamSession, [
        'id', 'exam', 'student', 'started_at', 'submitted_at', 'score', 'total_marks', 'passed',
        'answers', 'tab_switches', 'question_order', 'late_submission', 'status', 'deadline',
        'last_saved_at', 'auto_submitted',
    ], 'school_id'),
    'exam_answers': (ExamAnswer, ['id', 'session', 'question', 'answer', 'saved_at'], 'session__school_id'),
    'classes': (Class, [
        'id', 'name', 'year_group', 'arm', 'form_teacher', 'academic_year', 'created_at',
    ], 'school_id'),
    'levels': (Level, ['id', 'section', 'name', 'order', 'next_level', 'is_active'], 'school_id'),
    'teaching_assignments': (TeachingAssignment, [
        'id', 'teacher', 'subject', 'class_group', 'created_at',
    ], 'school_id'),
    'subject_groups': (SubjectGroup, ['id', 'name', 'year_group', 'created_at'], 'school_id'),
    'subject_group_subjects': (SubjectGroup.subjects.through, ['subjectgroup', 'subject'], 'subjectgroup__school_id'),
    'students': (StudentProfile, [
        'id', 'user', 'admission_no', 'class_group', 'guardian_name', 'guardian_phone',
        'guardian_email', 'student_status', 'academic_year',
    ], 'school_id'),
    'promotions': (PromotionBatch, [
        'id', 'target_class', 'moves', 'created_by', 'created_at', 'undone_at', 'undone_by',
    ], 'school_id'),
    'teachers': (TeacherProfile, [
        'id', 'user', 'qualification', 'subjects', 'date_joined', 'status', 'created_at',
    ], 'school_id'),
    'staff': (StaffProfile, [
        'id', 'user', 'designation', 'qualification', 'subjects', 'date_joined', 'status',
        'created_at',
    ], 'school_id'),
    'subjects': (Subject, [
        'id', 'name', 'code', 'year_group', 'teacher', 'is_core', 'grading_mode', 'created_at',
    ], 'school_id'),
    'timetables': (TimeTable, [
        'id', 'class_group', 'term', 'academic_year', 'is_published', 'start_time',
        'period_duration', 'period_count', 'short_break_after_period', 'short_break_duration',
        'long_break_after_period', 'long_break_duration', 'created_at',
    ], 'school_id'),
    'report_cards': (ReportCard, [
        'id', 'student', 'term', 'academic_year', 'grades', 'total_score', 'total_possible',
        'average', 'class_rank', 'grading_key', 'is_released', 'released_at', 'released_by', 'generated_at',
    ], 'school_id'),
    'attendance': (Attendance, [
        'id', 'student', 'class_group', 'date', 'status', 'marked_by', 'marked_at',
    ], 'school_id'),
    'grades': (Grade, [
        'id', 'student', 'subject', 'term', 'academic_year', 'ca1', 'ca2', 'assignment',
        'exam', 'total', 'grade', 'scores', 'results_status', 'submitted_by', 'submitted_at',
        'approved_by', 'approved_at', 'rejection_note', 'created_at',
    ], 'school_id'),
    'fee_items': (FeeItem, [
        'id', 'name', 'amount', 'class_group', 'year_group', 'arm', 'pricing_tiers', 'term',
        'academic_year', 'is_mandatory', 'created_at',
    ], 'school_id'),
    'fee_invoices': (FeeInvoice, [
        'id', 'student', 'fee_item', 'amount_due', 'amount_paid', 'status', 'due_date',
        'payment_method', 'paid_at', 'created_at',
    ], 'school_id'),
    'fee_invoice_items': (FeeInvoiceItem, [
        'id', 'invoice', 'fee_item', 'amount_due', 'amount_paid',
    ], 'invoice__school_id'),
    # `reference` is left out, like payment references on invoices.
    'fee_payments': (FeePayment, [
        'id', 'invoice', 'kind', 'amount', 'method', 'reason', 'reverses', 'recorded_by', 'created_at',
    ], 'school_id'),
    'announcements': (Announcement, [
        'id', 'title', 'body', 'audience', 'published_at', 'created_at',
    ], 'school_id'),
    # Tutorial centres: their own practice questions (not the shared bank) and their students' practice.
    'practice_questions': (BankQuestion, [
        'id', 'exam', 'subject', 'year', 'number', 'topic', 'text', 'options', 'answer', 'explanation',
        'figure', 'source', 'status', 'created_at',
    ], 'school_id'),
    'practice_attempts': (PracticeAttempt, [
        'id', 'student', 'exam', 'subject', 'mode', 'year', 'topic', 'question_ids', 'minutes',
        'started_at', 'finished_at', 'score', 'total',
    ], 'school_id'),
    'practice_answers': (PracticeAnswer, [
        'id', 'attempt', 'question', 'choice', 'correct', 'answered_at',
    ], 'attempt__school_id'),
    # Live classes: the schedule and who came. The room name and recording path are internal and left out.
    'live_classes': (LiveClass, [
        'id', 'batch', 'title', 'subject', 'tutor', 'starts_at', 'minutes', 'status', 'started_at', 'ended_at',
        'created_at',
    ], 'school_id'),
    'live_class_attendance': (LiveClassAttendance, [
        'id', 'live_class', 'user', 'first_joined_at', 'last_left_at', 'seconds',
    ], 'live_class__school_id'),
}

# Every other model the app has, with why it is not in a school's file. A test fails when a
# new model is in neither list.
LEFT_OUT = {
    'accounts.StudentAccessCode': 'Secret sign-in codes. They are never exported.',
    'audit.ActivityLog': 'The platform audit trail is not a school record to hand out.',
    'billing.Payment': 'What the school paid the platform: platform billing.',
    'billing.TermCalendar': 'Term dates are managed by the platform, not the school.',
    'comms.Notification': 'Short-lived alerts made automatically from other records.',
    'comms.PushSubscription': 'Device addresses and keys for phone alerts. They are secrets and are never exported.',
    'comms.AnnouncementRead': 'Who opened which announcement. Only drives unread marks; the announcements themselves are exported.',
    'imports.ImportRecord': 'Working copy of an uploaded file while it is checked; wiped when the import finishes. The people it made are exported as students and staff.',
    'messaging.MessageLog': 'A record of which messages went out, with masked addresses. It is the platform delivery record, not a school record.',
    'messaging.SuppressedAddress': 'Addresses that bounced or complained. Kept by the platform to protect its sending name.',
    'messaging.OptOut': 'People who stopped one kind of email. Kept by the platform, as a fingerprint of the address only.',
    'messaging.OneTimeCode': 'Short-lived sign-in and confirmation codes. They are never exported.',
    'messaging.SetPasswordToken': 'Single-use password links. They are secrets and are never exported.',
    'practice.QuestionReport': 'Notes to the platform team about questions that look wrong. They belong to the platform review, not the school.',
    'leads.DemoRequest': 'Sales enquiries to the platform. They belong to no school.',
    'locations.State': 'Public reference list, loaded again from seed data.',
    'locations.LGA': 'Public reference list, loaded again from seed data.',
    'hub.Hub': 'Exam hub laptops paired with the school: device keys and pairing codes. They are never exported.',
    'hub.HubIdentity': "Kept only on a hub laptop: its own private key. It is never exported.",
    'hub.ExamPack': 'Versions of exams sent to hubs, with their lock keys. Rebuilt from the exams; never exported.',
    'hub.HubPack': 'Locked exam packs kept on a hub laptop. Copies of exams, rebuilt by syncing.',
    'hub.OfflineBatch': 'Which exam batches are sat on the hub. A setting for the hub, chosen again in Settings.',
    'hub.ExamPin': 'Exam PINs for the hub. Secrets; they are never exported.',
    'hub.HubPin': 'PIN and password hashes kept on a hub laptop. Secrets; they are never exported.',
    'hub.TermPin': 'Students\u2019 hub PINs for a term. Secrets; they are never exported.',
    'hub.HubPinReplaced': 'New PINs given on a hub laptop for lost slips. Secrets; they are never exported.',
    'hub.ExamUnlockCodes': 'The code that opens an exam on the hub. A secret; never exported.',
    'hub.HubResult': 'Which hub attempts Clarriva received. The attempts themselves are exported as exam sessions.',
    'hub.HubResultSent': 'Kept on a hub laptop: which attempts it has sent to Clarriva.',
    'hub.HubLogEntry': 'Kept on a hub laptop: its own tamper record.',
    'hub.HubLogReceived': 'A hub\u2019s tamper record, used for warnings about its exams.',
    'hub.HubSyncState': 'Kept on a hub laptop: when it last synced with Clarriva.',
    'hub.HubExamReopen': 'Which admin asked for a closed hub exam to be opened again. A record of an action, not school data.',
    'hub.HubUnlockTry': 'Kept on a hub laptop: wrong unlock codes tried from each device.',
    'hub.HubUnlockLog': 'Kept on a hub laptop: when each exam was opened there, and whose codes opened it.',
}


def collect(school_id):
    """Every allowed record for one school, grouped by model name."""
    records = {}
    counts = {}
    for name, (model, fields, filter_field) in BACKUP_MODELS.items():
        if filter_field == 'id':
            rows = model.objects.filter(id=school_id)
        else:
            rows = model.objects.filter(**{filter_field: school_id})
        if name == 'users':
            # Platform admins are not part of a school's records.
            rows = rows.exclude(role='super_admin')
        rows = rows.order_by('id').values(*fields)
        records[name] = [dict(row) for row in rows]
        counts[name] = len(records[name])
    return {
        'school_id': str(school_id),
        'version': VERSION,
        'counts': counts,
        'records': records,
    }


def _key(passphrase, salt):
    raw = hashlib.pbkdf2_hmac('sha256', passphrase.encode('utf-8'), salt,
                              KDF_ITERATIONS, dklen=32)
    return base64.urlsafe_b64encode(raw)


def encrypt(payload, passphrase):
    """Wrap the payload in a small header and one encrypted blob."""
    salt = os.urandom(16)
    plain = json.dumps(payload, cls=DjangoJSONEncoder, ensure_ascii=False)
    token = Fernet(_key(passphrase, salt)).encrypt(plain.encode('utf-8'))
    return {
        'format': FORMAT,
        'version': VERSION,
        'encryption': {
            'method': 'fernet-pbkdf2-sha256',
            'iterations': KDF_ITERATIONS,
            'salt': base64.b64encode(salt).decode('ascii'),
        },
        'payload': token.decode('ascii'),
    }


def decrypt(wrapper, passphrase):
    """Open an exported file. Raises ``cryptography.fernet.InvalidToken`` on a wrong passphrase."""
    salt = base64.b64decode(wrapper['encryption']['salt'])
    token = wrapper['payload'].encode('ascii')
    plain = Fernet(_key(passphrase, salt)).decrypt(token)
    return json.loads(plain.decode('utf-8'))
