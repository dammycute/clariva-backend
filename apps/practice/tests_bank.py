"""The super admin's PDF upload to the shared bank: everything lands as a draft and a person publishes it."""
import pymupdf
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from .models import BankQuestion
from .pdfparse import read_pdf
from .tests import PracticeBase

UPLOAD, LIST = '/api/practice/bank/upload/', '/api/practice/bank/'
NO_STORAGE = override_settings(R2_ACCOUNT_ID='', R2_ACCESS_KEY_ID='', R2_SECRET_ACCESS_KEY='')


def make_pdf(lines):
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60
    for line in lines:
        page.insert_text((50, y), line, fontsize=11)
        y += 16
    return doc.tobytes()


PAPER = [
    'SECTION A - OBJECTIVE',
    '1. Which of these is a fruit?', 'A. Rice', 'B. Mango', 'C. Salt', 'D. Sand',
    '2. Two plus two is', 'A. 3', 'B. 4', 'C. 5',
    'SECTION B - ESSAY', '1. Discuss farming at length.',
    'ANSWER KEY', '1 B  2 B',
]


def upload(data=None, **extra):
    fields = {'exam': 'waec', 'subject': 'Economics', 'year': 2014,
              'file': SimpleUploadedFile('p.pdf', data or make_pdf(PAPER), content_type='application/pdf'), **extra}
    return fields


@NO_STORAGE
class BankUploadTest(PracticeBase):

    def setUp(self):
        super().setUp()
        self.admin = self.user('boss', 'super_admin')
        self.api.force_authenticate(self.admin)

    def test_reads_questions_options_and_answer_key(self):
        questions, notes = read_pdf(make_pdf(PAPER))
        self.assertEqual([q['number'] for q in questions], [1, 2])
        self.assertEqual(questions[0]['options']['B'], 'Mango')
        self.assertEqual([q['answer'] for q in questions], ['B', 'B'])
        self.assertTrue(notes['answer_key'])

    def test_upload_saves_drafts_only(self):
        r = self.api.post(UPLOAD, upload(), format='multipart')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['saved'], 2)
        rows = BankQuestion.objects.filter(school=None, subject='Economics', year=2014)
        self.assertEqual(rows.count(), 2)
        self.assertFalse(rows.exclude(status=BankQuestion.DRAFT).exists())

    def test_missing_answer_blocks_publishing_until_set(self):
        pdf = make_pdf(PAPER[:6])             # no answer key
        self.api.post(UPLOAD, upload(pdf), format='multipart')
        q = BankQuestion.objects.get(subject='Economics', number=1)
        self.assertIn('answer not set', q.problem)
        self.assertEqual(self.api.post(f'{LIST}{q.id}/publish/').status_code, 400)
        self.assertEqual(self.api.patch(f'{LIST}{q.id}/', {'answer': 'b'}, format='json').status_code, 200)
        self.assertEqual(self.api.post(f'{LIST}{q.id}/publish/').status_code, 200)
        q.refresh_from_db()
        self.assertEqual((q.status, q.answer, q.problem), ('published', 'B', ''))

    def test_a_published_question_is_not_overwritten_by_a_new_upload(self):
        self.api.post(UPLOAD, upload(), format='multipart')
        q = BankQuestion.objects.get(subject='Economics', number=1)
        self.api.post(f'{LIST}{q.id}/publish/')
        r = self.api.post(UPLOAD, upload(make_pdf(PAPER[:1] + ['1. Changed?', 'A. x', 'B. y', 'ANSWER KEY', '1 A'])),
                          format='multipart')
        self.assertEqual(r.data['kept_published'], 1)
        q.refresh_from_db()
        self.assertEqual((q.status, q.text), ('published', 'Which of these is a fruit?'))

    def test_bad_input_is_refused(self):
        bad = {'exam': 'ssce', 'subject': 'Nonsense', 'year': 1900}
        r = self.api.post(UPLOAD, upload(**bad), format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(set(r.data), {'exam', 'subject', 'year'})
        r = self.api.post(UPLOAD, upload(b'not a pdf at all'), format='multipart')
        self.assertIn('file', r.data)
        r = self.api.post(UPLOAD, upload(make_pdf(['Just a letter, no questions here'])), format='multipart')
        self.assertEqual(r.status_code, 400)

    def test_only_the_super_admin_can_use_it(self):
        for who in (self.user('adm', 'school_admin'), self.user('tt', 'teacher'), self.student):
            self.api.force_authenticate(who)
            self.assertEqual(self.api.post(UPLOAD, upload(), format='multipart').status_code, 403)
            self.assertEqual(self.api.get(LIST).status_code, 403)

    def test_papers_summary_and_delete(self):
        self.api.post(UPLOAD, upload(), format='multipart')
        rows = self.api.get(f'{LIST}papers/').data
        mine = [r for r in rows if r['subject'] == 'Economics'][0]
        self.assertEqual((mine['year'], mine['total'], mine['drafts']), (2014, 2, 2))
        q = BankQuestion.objects.get(subject='Economics', number=2)
        self.assertEqual(self.api.delete(f'{LIST}{q.id}/').status_code, 204)
