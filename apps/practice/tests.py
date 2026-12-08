"""Past questions practice: import checks, the three modes, answers kept on the server, progress."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.schools.centres import TUTORIAL_CENTRE
from apps.schools.models import School

from .importer import import_paper
from .models import BankQuestion, PracticeAttempt, QuestionReport

PASSWORD = 'Strong-pass-123'


def question(number, answer='A', topic='Indices', **extra):
    item = {'number': number, 'text': f'Question {number}: simplify $2^{number}$',
            'options': {'A': '1', 'B': '2', 'C': '3', 'D': '4'}, 'answer': answer,
            'explanation': 'Because.', 'topic': topic}
    item.update(extra)
    return item


def paper(year=2010, questions=None):
    return {'exam': 'waec', 'subject': 'Mathematics', 'year': year, 'source': 'test.pdf',
            'questions': questions if questions is not None else [question(n) for n in range(1, 6)]}


class ImportTest(TestCase):

    def test_good_questions_are_published(self):
        report = import_paper(paper())
        self.assertEqual((report['created'], report['published'], report['held']), (5, 5, []))
        self.assertEqual(BankQuestion.objects.filter(status='published', school=None).count(), 5)

    def test_problems_are_held_back_as_drafts(self):
        report = import_paper(paper(questions=[
            question(1, answer='E'),                       # not an option
            question(2, explanation=''),
            question(3, check='key says B, working gives C'),
            question(4, options={'A': 'x', 'Z': 'y'}),
            question(5),
        ]))
        self.assertEqual(report['published'], 1)
        held = dict(report['held'])
        self.assertIn('answer is not one of the options', held[1])
        self.assertIn('no explanation', held[2])
        self.assertIn('key says B', held[3])
        self.assertIn('options must be', held[4])
        self.assertEqual(BankQuestion.objects.filter(status='draft').count(), 4)

    def test_unknown_subject_and_repeated_numbers(self):
        report = import_paper({**paper(questions=[question(1), question(1)]), 'subject': 'Maths'})
        self.assertEqual(report['published'], 0)
        self.assertEqual(BankQuestion.objects.count(), 1)
        self.assertEqual(len(report['held']), 2)

    def test_a_topic_outside_the_syllabus_is_held(self):
        report = import_paper(paper(questions=[question(1, topic='Algebra stuff')]))
        self.assertEqual(report['published'], 0)
        self.assertIn('not in the syllabus', BankQuestion.objects.get(number=1).problem)

    def test_importing_again_updates_the_same_questions(self):
        import_paper(paper())
        fixed = paper()
        fixed['questions'][0]['answer'] = 'B'
        report = import_paper(fixed)
        self.assertEqual((report['created'], report['updated']), (0, 5))
        self.assertEqual(BankQuestion.objects.get(number=1).answer, 'B')


class PracticeBase(TestCase):

    def setUp(self):
        import_paper(paper(2010))
        import_paper(paper(2011, [question(n, topic='Sets') for n in range(1, 4)]))
        self.centre = School.objects.create(name='Bright', subdomain='bright-pr', school_type=TUTORIAL_CENTRE)
        self.student = self.user('stu', 'student')
        self.api = APIClient()
        self.api.force_authenticate(self.student)

    def user(self, name, role, school=None):
        return User.objects.create_user(username=name, email=f'{name}@x.test', password=PASSWORD, role=role,
                                        school=school or self.centre, first_name=name, last_name='Obi')

    def start(self, **body):
        return self.api.post('/api/practice/attempts/', {'exam': 'waec', 'subject': 'Mathematics', **body},
                             format='json')

    def answer(self, attempt, qid, choice):
        return self.api.post(f'/api/practice/attempts/{attempt}/answer/', {'question': qid, 'choice': choice},
                             format='json')


class AccessTest(PracticeBase):

    def test_only_centre_people_can_practise(self):
        school = School.objects.create(name='Queens', subdomain='queens-pr', school_type='Secondary')
        for user in (self.user('other', 'student', school), self.user('par', 'parent')):
            self.api.force_authenticate(user)
            self.assertEqual(self.api.get('/api/practice/catalog/').status_code, 403)

    def test_catalog_lists_years_topics_and_the_mock(self):
        res = self.api.get('/api/practice/catalog/')
        self.assertEqual(res.status_code, 200)
        [maths] = res.json()
        self.assertEqual(maths['questions'], 8)
        self.assertEqual([y['year'] for y in maths['years']], [2011, 2010])
        self.assertEqual({t['topic'] for t in maths['topics']}, {'Indices', 'Sets'})
        # Grouped by syllabus section, in syllabus order.
        self.assertEqual([(s['section'], s['questions'], [t['topic'] for t in s['topics']]) for s in maths['sections']],
                         [('Number and numeration', 8, ['Indices', 'Sets'])])
        self.assertEqual(maths['mock'], {'questions': 50, 'minutes': 90})

    def test_drafts_and_other_centres_questions_are_not_seen(self):
        other = School.objects.create(name='Other', subdomain='other-pr', school_type=TUTORIAL_CENTRE)
        import_paper(paper(2012), school=other)
        BankQuestion.objects.filter(year=2011, number=1).update(status='draft')
        [maths] = self.api.get('/api/practice/catalog/').json()
        self.assertEqual(maths['questions'], 7)

    def test_someone_elses_attempt_is_not_found(self):
        attempt = self.start(mode='year', year=2010).json()['id']
        self.api.force_authenticate(self.user('stu2', 'student'))
        self.assertEqual(self.api.get(f'/api/practice/attempts/{attempt}/').status_code, 404)


class PracticeModeTest(PracticeBase):

    def test_by_year_keeps_the_paper_order_and_hides_answers(self):
        res = self.start(mode='year', year=2010)
        self.assertEqual(res.status_code, 201, res.content)
        questions = res.json()['questions']
        self.assertEqual([q['number'] for q in questions], [1, 2, 3, 4, 5])
        self.assertTrue(all('answer' not in q and 'explanation' not in q for q in questions))

    def test_an_answer_comes_back_with_the_explanation_and_is_final(self):
        attempt = self.start(mode='year', year=2010).json()
        qid = attempt['questions'][0]['id']
        res = self.answer(attempt['id'], qid, 'B')
        self.assertEqual(res.json()['correct'], False)
        self.assertEqual((res.json()['answer'], res.json()['explanation']), ('A', 'Because.'))
        again = self.answer(attempt['id'], qid, 'A')
        self.assertEqual(again.json()['your_choice'], 'B')
        self.assertFalse(again.json()['correct'])
        # Only the answered question is revealed on reload.
        shown = self.api.get(f'/api/practice/attempts/{attempt["id"]}/').json()['questions']
        self.assertIn('answer', shown[0])
        self.assertNotIn('answer', shown[1])

    def test_by_topic_picks_from_that_topic(self):
        res = self.start(mode='topic', topic='Sets', count=2)
        self.assertEqual(len(res.json()['questions']), 2)
        self.assertTrue(all(q['topic'] == 'Sets' for q in res.json()['questions']))

    def test_by_section_picks_from_all_its_topics(self):
        res = self.start(mode='topic', section='Number and numeration', count=50)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((len(res.json()['questions']), res.json()['topic']), (8, 'Number and numeration'))
        self.assertEqual(self.start(mode='topic', section='Mensuration').status_code, 400)

    def test_a_shared_passage_comes_with_the_question(self):
        BankQuestion.objects.filter(year=2010, number=1).update(passage='Read this first.')
        questions = self.start(mode='year', year=2010).json()['questions']
        self.assertEqual((questions[0]['passage'], questions[1]['passage']), ('Read this first.', ''))

    def test_nothing_to_practise_is_said_plainly(self):
        res = self.start(mode='year', year=1999)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.start(mode='other').status_code, 400)

    def test_a_question_outside_the_practice_or_a_bad_choice_is_refused(self):
        attempt = self.start(mode='topic', topic='Sets').json()
        outside = BankQuestion.objects.get(year=2010, number=1)
        self.assertEqual(self.answer(attempt['id'], str(outside.pk), 'A').status_code, 400)
        self.assertEqual(self.answer(attempt['id'], attempt['questions'][0]['id'], 'Z').status_code, 400)


class MockTest(PracticeBase):

    def test_a_mock_shows_nothing_until_it_is_finished(self):
        attempt = self.start(mode='mock').json()
        self.assertEqual(len(attempt['questions']), 8)            # fewer than 50 in the bank
        self.assertIsNotNone(attempt['ends_at'])
        right = BankQuestion.objects.get(pk=attempt['questions'][0]['id']).answer
        res = self.answer(attempt['id'], attempt['questions'][0]['id'], 'D')
        self.assertEqual(res.json(), {'question': attempt['questions'][0]['id'], 'your_choice': 'D'})
        self.answer(attempt['id'], attempt['questions'][0]['id'], right)       # may change its mind
        self.assertEqual(self.api.get('/api/practice/progress/').json()['subjects'], [])
        done = self.api.post(f'/api/practice/attempts/{attempt["id"]}/finish/').json()
        self.assertEqual((done['score'], done['total']), (1, 8))
        self.assertTrue(all('answer' in q for q in done['questions']))
        self.assertEqual(self.answer(attempt['id'], attempt['questions'][1]['id'], 'A').status_code, 400)

    def test_answers_after_the_time_are_refused_and_it_finishes(self):
        attempt = self.start(mode='mock').json()
        PracticeAttempt.objects.filter(pk=attempt['id']).update(
            started_at=timezone.now() - timedelta(minutes=95))
        res = self.answer(attempt['id'], attempt['questions'][0]['id'], 'A')
        self.assertEqual(res.status_code, 400)
        self.assertIsNotNone(PracticeAttempt.objects.get(pk=attempt['id']).finished_at)


class ProgressTest(PracticeBase):

    def test_scores_per_subject_and_topic_and_weak_topics(self):
        attempt = self.start(mode='year', year=2010).json()
        for i, q in enumerate(attempt['questions']):
            self.answer(attempt['id'], q['id'], 'A' if i == 0 else 'B')     # 1 of 5 right
        self.api.post(f'/api/practice/attempts/{attempt["id"]}/finish/')
        data = self.api.get('/api/practice/progress/').json()
        self.assertEqual(data['subjects'][0]['percent'], 20)
        self.assertEqual(data['weak_topics'][0]['topic'], 'Indices')
        self.assertEqual(data['recent'][0]['score'], 1)

    def test_a_tutor_sees_a_student_but_a_student_does_not_see_another(self):
        tutor = self.user('tut', 'teacher')
        other = self.user('stu3', 'student')
        self.assertEqual(self.api.get(f'/api/practice/progress/?student={other.pk}').status_code, 403)
        self.api.force_authenticate(tutor)
        res = self.api.get(f'/api/practice/progress/?student={self.student.pk}')
        self.assertEqual(res.json()['student']['name'], 'stu Obi')


class ReportTest(PracticeBase):

    def test_a_report_needs_the_question_answered_first(self):
        attempt = self.start(mode='year', year=2010).json()
        qid = attempt['questions'][0]['id']
        body = {'question': qid, 'note': 'Answer should be C'}
        self.assertEqual(self.api.post('/api/practice/reports/', body, format='json').status_code, 400)
        self.answer(attempt['id'], qid, 'A')
        self.assertEqual(self.api.post('/api/practice/reports/', body, format='json').status_code, 201)
        self.assertEqual(QuestionReport.objects.get().note, 'Answer should be C')


class BatchProgressTest(PracticeBase):

    def setUp(self):
        super().setUp()
        from apps.classes.models import Class
        from apps.students.models import StudentProfile
        self.batch = Class.objects.create(school=self.centre, name='JAMB Morning')
        self.empty = Class.objects.create(school=self.centre, name='WAEC Evening')
        StudentProfile.objects.create(user=self.student, school=self.centre, class_group=self.batch,
                                      admission_no='C001')
        self.idle = self.user('idle', 'student')
        StudentProfile.objects.create(user=self.idle, school=self.centre, class_group=self.batch)
        attempt = self.start(mode='year', year=2010).json()
        for q, choice in zip(attempt['questions'], 'AAB'):
            self.answer(attempt['id'], q['id'], choice)
        self.tutor = self.user('tutor', 'teacher')

    def test_a_tutor_sees_each_student_and_the_batch_scores(self):
        self.api.force_authenticate(self.tutor)
        batches = self.api.get('/api/practice/batches/').json()
        self.assertEqual([(b['name'], b['students'], b['active_this_week']) for b in batches],
                         [('JAMB Morning', 2, 1), ('WAEC Evening', 0, 0)])
        res = self.api.get(f'/api/practice/batches/{self.batch.pk}/').json()
        rows = {r['name']: r for r in res['students']}
        self.assertEqual((rows['stu Obi']['answered'], rows['stu Obi']['right'], rows['stu Obi']['percent']),
                         (3, 2, 67))
        self.assertEqual(rows['idle Obi']['answered'], 0)
        self.assertIsNone(rows['idle Obi']['last_active'])
        self.assertEqual(res['subjects'][0]['answered'], 3)

    def test_students_and_other_centres_cannot_see_a_batch(self):
        self.assertEqual(self.api.get('/api/practice/batches/').status_code, 403)
        other = School.objects.create(name='Other', subdomain='other-bp', school_type=TUTORIAL_CENTRE)
        self.api.force_authenticate(self.user('outsider', 'teacher', other))
        self.assertEqual(self.api.get(f'/api/practice/batches/{self.batch.pk}/').status_code, 404)
        self.assertEqual(self.api.get('/api/practice/batches/').json(), [])
