"""A centre's own questions: tutors write them, only that centre sees them, students never get the answers here."""
from django.test import SimpleTestCase, override_settings

from apps.schools.centres import TUTORIAL_CENTRE
from apps.schools.models import School

from .models import BankQuestion, figure_url
from .tests import PracticeBase

URL = '/api/practice/own/'


def body(**extra):
    return {'exam': 'waec', 'subject': 'Mathematics', 'topic': 'Sets', 'text': 'What is 2 + 2?',
            'options': {'A': '3', 'B': '4', 'C': '5'}, 'answer': 'b', 'explanation': 'Add them.',
            'status': 'published', **extra}


class OwnQuestionTest(PracticeBase):

    def setUp(self):
        super().setUp()
        self.tutor = self.user('tut', 'teacher')
        self.api.force_authenticate(self.tutor)

    def test_tutor_adds_a_question_for_the_centre(self):
        r = self.api.post(URL, body(), format='json')
        self.assertEqual(r.status_code, 201, r.data)
        q = BankQuestion.objects.get(pk=r.data['id'])
        self.assertEqual(q.school, self.centre)
        self.assertEqual(q.answer, 'B')

    def test_it_shows_in_the_centres_practice_only(self):
        self.api.post(URL, body(), format='json')
        self.api.force_authenticate(self.student)
        maths = next(p for p in self.api.get('/api/practice/catalog/').data if p['subject'] == 'Mathematics')
        other = School.objects.create(name='Other', subdomain='other-own', school_type=TUTORIAL_CENTRE)
        self.api.force_authenticate(self.user('stu2', 'student', other))
        other_maths = next(p for p in self.api.get('/api/practice/catalog/').data if p['subject'] == 'Mathematics')
        self.assertEqual(maths['questions'], other_maths['questions'] + 1)

    def test_drafts_stay_out_of_practice(self):
        self.api.post(URL, body(status='draft'), format='json')
        self.api.force_authenticate(self.student)
        r = self.api.post('/api/practice/attempts/', {'exam': 'waec', 'subject': 'Mathematics', 'topic': 'Sets', 'mode': 'topic',
                                                      'count': 50}, format='json')
        texts = [q['text'] for q in r.data['questions']]
        self.assertNotIn('What is 2 + 2?', texts)

    def test_students_cannot_read_or_write(self):
        self.api.post(URL, body(), format='json')
        self.api.force_authenticate(self.student)
        self.assertEqual(self.api.get(URL).status_code, 403)
        self.assertEqual(self.api.post(URL, body(), format='json').status_code, 403)

    def test_shared_bank_and_other_centres_are_not_listed_or_editable(self):
        other = School.objects.create(name='Other', subdomain='other-own2', school_type=TUTORIAL_CENTRE)
        theirs = BankQuestion.objects.create(school=other, exam='waec', subject='Mathematics', text='x',
                                             options={'A': '1', 'B': '2'}, answer='A', status='published')
        shared = BankQuestion.objects.filter(school__isnull=True).first()
        self.assertEqual(self.api.get(URL).data['count'], 0)
        for q in (theirs, shared):
            self.assertEqual(self.api.patch(f'{URL}{q.pk}/', {'text': 'changed'}, format='json').status_code, 404)
            self.assertEqual(self.api.delete(f'{URL}{q.pk}/').status_code, 404)

    def test_checks_options_and_answer(self):
        r = self.api.post(URL, body(options={'A': 'only one'}, answer='A'), format='json')
        self.assertIn('options', r.data)
        r = self.api.post(URL, body(answer='D'), format='json')
        self.assertIn('answer', r.data)
        r = self.api.post(URL, body(options={'A': '1', 'C': '3'}, answer='A'), format='json')
        self.assertIn('options', r.data)

    def test_same_year_and_number_twice_is_refused(self):
        self.assertEqual(self.api.post(URL, body(year=2020, number=1), format='json').status_code, 201)
        r = self.api.post(URL, body(year=2020, number=1), format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('number', r.data)

    def test_schools_that_are_not_centres_cannot_use_it(self):
        school = School.objects.create(name='Queens', subdomain='queens-own', school_type='Secondary')
        self.api.force_authenticate(self.user('t2', 'teacher', school))
        self.assertEqual(self.api.get(URL).status_code, 403)

    def test_edit_and_delete(self):
        qid = self.api.post(URL, body(), format='json').data['id']
        r = self.api.patch(f'{URL}{qid}/', {'answer': 'C'}, format='json')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.data['answer'], 'C')
        self.assertEqual(self.api.delete(f'{URL}{qid}/').status_code, 204)


class FigureUrlTest(SimpleTestCase):

    def test_pictures_come_from_r2_when_set(self):
        with override_settings(PRACTICE_FIGURES_URL='https://media.example.com'):
            self.assertEqual(figure_url('/practice/waec/x.png'), 'https://media.example.com/practice/waec/x.png')
            self.assertEqual(figure_url(''), '')
        with override_settings(PRACTICE_FIGURES_URL=''):
            self.assertEqual(figure_url('/practice/waec/x.png'), '/practice/waec/x.png')
