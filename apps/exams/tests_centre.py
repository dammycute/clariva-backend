"""Tutorial centre CBT (TUTORIAL_CENTRES_PLAN.md, section 3): JAMB mock scores out of 400, explanations shown
after results, and questions added from the past-questions bank."""
from django.urls import reverse

from apps.practice.importer import import_paper
from apps.schools.centres import TUTORIAL_CENTRE

from .models import Question
from .tests_cbt import CBTBase


def bank_question(number, topic='Indices'):
    return {'number': number, 'text': f'Bank question {number}', 'options': {'A': 'one', 'B': 'two', 'C': 'three', 'D': 'four'},
            'answer': 'C', 'explanation': f'Why {number}.', 'topic': topic}


class CentreBase(CBTBase):

    def setUp(self):
        super().setUp()
        self.school.school_type = TUTORIAL_CENTRE
        self.school.save()

    def sit(self, answers, user=None):
        user = user or self.student
        session = self.start(user).json()['session_id']
        return self.client_for(user).post(reverse('examsession-submit', kwargs={'pk': session}),
                                          {'answers': answers}, format='json'), session


class JambMockTest(CentreBase):

    def test_each_subject_is_scored_out_of_100(self):
        self.exam.format = 'jamb'
        self.exam.save()
        Question.objects.filter(pk__in=[self.q1.pk, self.q2.pk]).update(section='Use of English')
        Question.objects.filter(pk=self.q3.pk).update(section='Mathematics')
        # English: q1 right (2 marks) and q2 wrong (1 mark) = 67; Maths: q3 right = 100.
        res, _ = self.sit({str(self.q1.id): '4', str(self.q2.id): 'True', str(self.q3.id): '27'})
        data = res.json()
        self.assertEqual([(s['section'], s['score']) for s in data['sections']],
                         [('Use of English', 67), ('Mathematics', 100)])
        self.assertEqual((data['jamb_score'], data['jamb_out_of']), (167, 200))

    def test_a_standard_exam_has_no_jamb_score(self):
        res, _ = self.sit(self.right)
        self.assertNotIn('jamb_score', res.json())

    def test_questions_carry_their_section_but_never_the_explanation(self):
        self.q1.section, self.q1.explanation = 'Physics', 'Secret reasoning'
        self.q1.save()
        questions = self.start().json()['questions']
        q1 = next(q for q in questions if q['id'] == str(self.q1.id))
        self.assertEqual(q1['section'], 'Physics')
        self.assertNotIn('explanation', q1)
        self.assertNotIn('Secret reasoning', str(questions))


class ReviewTest(CentreBase):

    def review(self, session):
        return self.client_for(self.student).get(reverse('examsession-review', kwargs={'pk': session}))

    def test_review_shows_the_right_answer_and_why_once_results_are_visible(self):
        self.exam.show_explanations = True
        self.exam.save()
        self.q1.explanation = '2 + 2 = 4.'
        self.q1.save()
        res, session = self.sit({str(self.q1.id): '3'})
        self.assertTrue(res.json()['review'])
        q1 = next(q for q in self.review(session).json()['questions'] if q['id'] == str(self.q1.id))
        self.assertEqual((q1['your_answer'], q1['correct'], q1['answer'], q1['explanation']), ('3', False, '4', '2 + 2 = 4.'))

    def test_no_review_for_a_test_or_while_results_are_held(self):
        _, session = self.sit(self.right)
        self.assertEqual(self.review(session).status_code, 403)          # show_explanations is off
        self.exam.show_explanations, self.exam.release_mode = True, 'on_release'
        self.exam.save()
        self.assertEqual(self.review(session).status_code, 403)          # results held

    def test_another_student_cannot_review_my_attempt(self):
        self.exam.show_explanations = True
        self.exam.save()
        _, session = self.sit(self.right)
        res = self.client_for(self.other_student).get(reverse('examsession-review', kwargs={'pk': session}))
        self.assertIn(res.status_code, (403, 404))


class AddFromBankTest(CentreBase):

    def setUp(self):
        super().setUp()
        import_paper({'exam': 'waec', 'subject': 'Mathematics', 'year': 2015, 'source': 't.pdf',
                      'questions': [bank_question(n) for n in range(1, 6)]})
        self.draft = self.exam
        self.draft.status = 'draft'
        self.draft.save()
        Question.objects.filter(exam=self.draft).delete()

    def add(self, user=None, **body):
        return self.client_for(user or self.teacher).post(
            reverse('exam-add-from-bank', kwargs={'pk': self.draft.pk}),
            {'exam': 'waec', 'subject': 'Mathematics', **body}, format='json')

    def test_a_whole_paper_is_copied_in_order_with_explanations(self):
        res = self.add(year=2015)
        self.assertEqual(res.json(), {'added': 5, 'skipped': 0})
        first = Question.objects.filter(exam=self.draft).order_by('order').first()
        self.assertEqual((first.body, first.options, first.correct_answer, first.explanation),
                         ('Bank question 1', ['one', 'two', 'three', 'four'], 'three', 'Why 1.'))
        self.assertEqual(self.add(year=2015).json(), {'added': 0, 'skipped': 5})     # no duplicates

    def test_a_jamb_mock_puts_questions_under_the_subject(self):
        self.draft.format = 'jamb'
        self.draft.save()
        self.add(year=2015, count=2)
        self.assertEqual(set(Question.objects.filter(exam=self.draft).values_list('section', flat=True)),
                         {'Mathematics'})

    def test_only_centres_and_people_who_manage_the_exam(self):
        self.assertIn(self.add(user=self.other_teacher, year=2015).status_code, (403, 404))
        self.school.school_type = 'Secondary'
        self.school.save()
        self.assertEqual(self.add(year=2015).status_code, 403)

    def test_nothing_found_is_said_plainly(self):
        res = self.add(year=1999)
        self.assertEqual(res.status_code, 400)
        self.assertIn('no past questions', res.json()['error'])
