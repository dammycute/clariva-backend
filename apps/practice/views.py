"""Past questions practice API (TUTORIAL_CENTRES_PLAN.md, section 5).

Answer keys stay on the server: a question's answer and explanation are sent only after the student has
answered it, and in a timed mock only after the mock is finished.
"""
import random
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.permissions import STAFF_WRITE_ROLES
from apps.schools.centres import is_centre

from .models import EXAMS, BankQuestion, PracticeAnswer, PracticeAttempt, QuestionReport, figure_url
from .syllabus import grouped, section_of, section_topics

# A timed mock of one subject: (questions, minutes). WAEC objective papers are about 50 in 90 minutes;
# a JAMB subject is 40 questions in the 2-hour, 4-subject exam, so about 30 minutes.
MOCK = {'waec': (50, 90), 'neco': (60, 90), 'jamb': (40, 30)}
TOPIC_DEFAULT, TOPIC_MAX = 20, 50
GRACE = timedelta(minutes=1)      # for a slow network at the very end of a mock
PRACTICE_ROLES = STAFF_WRITE_ROLES + ('student',)   # tutors may try it too; parents may not


class CentreMember(permissions.IsAuthenticated):
    """Practice is part of the tutorial centre product: people of a centre only."""
    message = 'Past questions practice is for tutorial centres.'

    def has_permission(self, request, view):
        user = request.user
        return (super().has_permission(request, view) and user.role in PRACTICE_ROLES
                and is_centre(user.school))


def visible(user):
    """Published questions this user may practise: the shared bank and the centre's own."""
    return BankQuestion.objects.filter(Q(school__isnull=True) | Q(school_id=user.school_id),
                                       status=BankQuestion.PUBLISHED)


def counted(answers):
    """Answers that may be shown as right or wrong: not those of a mock that is still running."""
    return answers.filter(Q(attempt__finished_at__isnull=False) | ~Q(attempt__mode=PracticeAttempt.MOCK))


def deadline(attempt):
    return attempt.started_at + timedelta(minutes=attempt.minutes) if attempt.minutes else None


def time_up(attempt):
    end = deadline(attempt)
    return end is not None and timezone.now() > end + GRACE


def finish(attempt):
    if attempt.finished_at is None:
        attempt.score = attempt.answers.filter(correct=True).count()
        attempt.total = len(attempt.question_ids)
        attempt.finished_at = timezone.now()
        attempt.save(update_fields=['score', 'total', 'finished_at'])
    return attempt


def question_data(q, answer, reveal):
    data = {'id': str(q.pk), 'number': q.number, 'year': q.year, 'topic': q.topic, 'text': q.text,
            'passage': q.passage, 'options': q.options, 'figure': figure_url(q.figure), 'your_choice': answer.choice if answer else None}
    if reveal and answer:
        data.update(correct=answer.correct, answer=q.answer, explanation=q.explanation)
    elif reveal and answer is None and q.answer:
        data.update(correct=None, answer=q.answer, explanation=q.explanation)
    return data


def attempt_data(attempt, with_questions=True):
    end = deadline(attempt)
    data = {'id': str(attempt.pk), 'exam': attempt.exam, 'subject': attempt.subject, 'mode': attempt.mode,
            'year': attempt.year, 'topic': attempt.topic, 'started_at': attempt.started_at,
            'ends_at': end, 'finished_at': attempt.finished_at, 'score': attempt.score,
            'total': attempt.total or len(attempt.question_ids)}
    if not with_questions:
        return data
    by_id = {str(q.pk): q for q in BankQuestion.objects.filter(pk__in=attempt.question_ids)}
    answers = {str(a.question_id): a for a in attempt.answers.all()}
    finished = attempt.finished_at is not None
    questions = []
    for qid in attempt.question_ids:
        q = by_id.get(qid)
        if q is None:
            continue                     # taken out of the bank since
        answer = answers.get(qid)
        # Practice shows each answer once it is answered; a mock shows everything once finished.
        reveal = finished if attempt.mode == PracticeAttempt.MOCK else (answer is not None or finished)
        questions.append(question_data(q, answer, reveal))
    data['questions'] = questions
    data['answered'] = len(answers)
    return data


class CatalogView(APIView):
    """What can be practised: per exam and subject, the years and topics with their question counts.

    `sections` groups the topics by syllabus section, in syllabus order."""
    permission_classes = (CentreMember,)

    def get(self, request):
        rows = visible(request.user).values('exam', 'subject', 'year', 'topic').annotate(n=Count('id'))
        papers = {}
        for row in rows:
            key = (row['exam'], row['subject'])
            paper = papers.setdefault(key, {'exam': row['exam'], 'exam_name': dict(EXAMS)[row['exam']],
                                            'subject': row['subject'], 'questions': 0, 'years': {}, 'topics': {}})
            paper['questions'] += row['n']
            if row['year']:
                paper['years'][row['year']] = paper['years'].get(row['year'], 0) + row['n']
            if row['topic']:
                paper['topics'][row['topic']] = paper['topics'].get(row['topic'], 0) + row['n']
        result = []
        for paper in sorted(papers.values(), key=lambda p: (p['exam'], p['subject'])):
            paper['years'] = [{'year': y, 'questions': n} for y, n in sorted(paper['years'].items(), reverse=True)]
            paper['sections'] = grouped(paper['exam'], paper['subject'], paper['topics'])
            paper['topics'] = [t for group in paper['sections'] for t in group['topics']]
            paper['mock'] = dict(zip(('questions', 'minutes'), MOCK[paper['exam']]))
            result.append(paper)
        return Response(result)


class AttemptListView(APIView):
    permission_classes = (CentreMember,)

    def get(self, request):
        attempts = PracticeAttempt.objects.filter(student=request.user)[:20]
        return Response([attempt_data(a, with_questions=False) for a in attempts])

    def post(self, request):
        exam, subject = request.data.get('exam'), request.data.get('subject')
        mode = request.data.get('mode')
        pool = visible(request.user).filter(exam=exam, subject=subject)
        values = {'exam': exam, 'subject': subject, 'mode': mode}
        if mode == PracticeAttempt.YEAR:
            year = AttemptListView._count(request.data.get('year'), None, 9999)
            ids = list(pool.filter(year=year).order_by('number').values_list('id', flat=True))
            values['year'] = year
        elif mode == PracticeAttempt.TOPIC:
            # One topic, or a whole syllabus section (all its topics).
            topic, section = str(request.data.get('topic') or ''), str(request.data.get('section') or '')
            count = self._count(request.data.get('count'), TOPIC_DEFAULT, TOPIC_MAX)
            chosen = pool.filter(topic=topic) if topic else pool.filter(topic__in=section_topics(exam, subject, section))
            ids = self._pick(chosen, count)
            values['topic'] = topic or section
        elif mode == PracticeAttempt.MOCK:
            if exam not in MOCK:
                return Response({'error': 'Unknown exam.'}, status=status.HTTP_400_BAD_REQUEST)
            count, minutes = MOCK[exam]
            ids = self._pick(pool, count)
            values['minutes'] = minutes
        else:
            return Response({'error': 'Choose by year, by topic or a timed mock.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not ids:
            return Response({'error': 'There are no questions for that choice yet.'},
                            status=status.HTTP_400_BAD_REQUEST)
        attempt = PracticeAttempt.objects.create(
            school_id=request.user.school_id, student=request.user, question_ids=[str(i) for i in ids],
            total=len(ids), **values)
        return Response(attempt_data(attempt), status=status.HTTP_201_CREATED)

    @staticmethod
    def _count(value, default, most):
        try:
            return max(1, min(int(value), most))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _pick(qs, count):
        ids = list(qs.values_list('id', flat=True))
        return random.sample(ids, min(count, len(ids)))


def own_attempt(request, pk):
    return get_object_or_404(PracticeAttempt, pk=pk, student=request.user)


class AttemptView(APIView):
    permission_classes = (CentreMember,)

    def get(self, request, pk):
        attempt = own_attempt(request, pk)
        if attempt.finished_at is None and time_up(attempt):
            finish(attempt)
        return Response(attempt_data(attempt))


class AnswerView(APIView):
    """Save one answer. Practice: the answer and explanation come back at once and the choice is final.
    Mock: the choice can change until the mock ends, and nothing is shown until then."""
    permission_classes = (CentreMember,)

    def post(self, request, pk):
        attempt = own_attempt(request, pk)
        qid, choice = str(request.data.get('question') or ''), str(request.data.get('choice') or '')
        if attempt.finished_at is not None:
            return Response({'error': 'This practice is finished.'}, status=status.HTTP_400_BAD_REQUEST)
        if time_up(attempt):
            finish(attempt)
            return Response({'error': 'Time is up.'}, status=status.HTTP_400_BAD_REQUEST)
        if qid not in attempt.question_ids:
            return Response({'error': 'That question is not in this practice.'}, status=status.HTTP_400_BAD_REQUEST)
        question = get_object_or_404(BankQuestion, pk=qid)
        if choice not in question.options:
            return Response({'error': 'Choose one of the options.'}, status=status.HTTP_400_BAD_REQUEST)
        correct = choice == question.answer
        mock = attempt.mode == PracticeAttempt.MOCK
        if mock:
            answer, _ = PracticeAnswer.objects.update_or_create(
                attempt=attempt, question=question, defaults={'choice': choice, 'correct': correct})
            return Response({'question': qid, 'your_choice': answer.choice})
        try:
            with transaction.atomic():
                answer = PracticeAnswer.objects.create(attempt=attempt, question=question,
                                                       choice=choice, correct=correct)
        except IntegrityError:
            answer = PracticeAnswer.objects.get(attempt=attempt, question=question)   # first answer stands
        return Response(question_data(question, answer, reveal=True))


class FinishView(APIView):
    permission_classes = (CentreMember,)

    def post(self, request, pk):
        return Response(attempt_data(finish(own_attempt(request, pk))))


class ProgressView(APIView):
    """Score per subject and topic, weakest topics and recent results. Tutors may look at one of their students."""
    permission_classes = (CentreMember,)

    def get(self, request):
        student = request.user
        wanted = request.query_params.get('student')
        if wanted and wanted != str(request.user.pk):
            if request.user.role not in STAFF_WRITE_ROLES:
                return Response({'error': 'Not allowed.'}, status=status.HTTP_403_FORBIDDEN)
            student = get_object_or_404(User, pk=wanted, school_id=request.user.school_id, role='student')
        return Response(progress(student))


def progress(student):
    answers = counted(PracticeAnswer.objects.filter(attempt__student=student))
    right = Count('id', filter=Q(correct=True))

    def rows(*fields):
        out = []
        for row in answers.values(*fields).annotate(answered=Count('id'), right=right):
            row['percent'] = round(100 * row['right'] / row['answered']) if row['answered'] else 0
            out.append(row)
        return out

    subjects = [{'exam': r['attempt__exam'], 'subject': r['attempt__subject'], 'answered': r['answered'],
                 'right': r['right'], 'percent': r['percent']} for r in rows('attempt__exam', 'attempt__subject')]
    topics = [{'exam': r['attempt__exam'], 'subject': r['attempt__subject'], 'topic': r['question__topic'],
               'section': section_of(r['attempt__exam'], r['attempt__subject'], r['question__topic']),
               'answered': r['answered'], 'right': r['right'], 'percent': r['percent']}
              for r in rows('attempt__exam', 'attempt__subject', 'question__topic') if r['question__topic']]
    # Weak: at least 5 answered and under 50%, weakest first.
    weak = sorted((t for t in topics if t['answered'] >= 5 and t['percent'] < 50), key=lambda t: t['percent'])
    recent = PracticeAttempt.objects.filter(student=student, finished_at__isnull=False)[:10]
    return {
        'student': {'id': str(student.pk), 'name': student.get_full_name()},
        'subjects': sorted(subjects, key=lambda s: (s['exam'], s['subject'])),
        'topics': sorted(topics, key=lambda t: (t['exam'], t['subject'], t['topic'])),
        'weak_topics': weak[:5],
        'recent': [attempt_data(a, with_questions=False) for a in recent],
    }


class ReportView(APIView):
    """Report a wrong answer or explanation on a question the user has already seen answered."""
    permission_classes = (CentreMember,)

    def post(self, request):
        note = str(request.data.get('note') or '').strip()
        qid = str(request.data.get('question') or '')
        if not note:
            return Response({'error': 'Say what looks wrong.'}, status=status.HTTP_400_BAD_REQUEST)
        question = get_object_or_404(visible(request.user), pk=qid)
        if not counted(PracticeAnswer.objects.filter(attempt__student=request.user, question=question)).exists():
            return Response({'error': 'Answer the question first.'}, status=status.HTTP_400_BAD_REQUEST)
        QuestionReport.objects.create(question=question, school_id=request.user.school_id,
                                      user=request.user, note=note[:500])
        return Response({'ok': True}, status=status.HTTP_201_CREATED)


class TutorOnly(CentreMember):
    message = 'Only tutors and centre admins can see batch progress.'

    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.user.role in STAFF_WRITE_ROLES


def batch_students(school_id, batch):
    return (User.objects.filter(school_id=school_id, role='student', is_active=True,
                                student_profile__class_group=batch)
            .select_related('student_profile').order_by('first_name', 'last_name'))


class BatchListView(APIView):
    """The centre's batches, with how many students practised in the last 7 days."""
    permission_classes = (TutorOnly,)

    def get(self, request):
        from apps.classes.models import Class
        since = timezone.now() - timedelta(days=7)
        batches = (Class.objects.filter(school_id=request.user.school_id).order_by('name')
                   .annotate(students=Count('studentprofile', filter=Q(studentprofile__user__is_active=True),
                                            distinct=True)))
        active = dict(PracticeAnswer.objects.filter(attempt__school_id=request.user.school_id,
                                                    answered_at__gte=since)
                      .values('attempt__student__student_profile__class_group')
                      .annotate(n=Count('attempt__student', distinct=True))
                      .values_list('attempt__student__student_profile__class_group', 'n'))
        return Response([{'id': str(b.pk), 'name': b.name, 'students': b.students,
                          'active_this_week': active.get(b.pk, 0)} for b in batches])


class BatchView(APIView):
    """One batch: each student's practice so far, the batch score per subject and its weakest topics."""
    permission_classes = (TutorOnly,)

    def get(self, request, pk):
        from apps.classes.models import Class
        batch = get_object_or_404(Class, pk=pk, school_id=request.user.school_id)
        students = list(batch_students(request.user.school_id, batch))
        answers = counted(PracticeAnswer.objects.filter(attempt__student__in=students))
        right = Count('id', filter=Q(correct=True))

        def percent(row):
            return round(100 * row['right'] / row['answered']) if row['answered'] else 0

        per_student = {r['attempt__student']: r for r in answers.values('attempt__student').annotate(
            answered=Count('id'), right=right)}
        last = dict(PracticeAnswer.objects.filter(attempt__student__in=students)
                    .values('attempt__student').annotate(last=Max('answered_at'))
                    .values_list('attempt__student', 'last'))
        done = dict(PracticeAttempt.objects.filter(student__in=students, finished_at__isnull=False)
                    .values('student').annotate(n=Count('id')).values_list('student', 'n'))
        rows = []
        for s in students:
            r = per_student.get(s.pk, {'answered': 0, 'right': 0})
            rows.append({'id': str(s.pk), 'name': s.get_full_name() or s.username,
                         'admission_no': s.student_profile.admission_no, 'answered': r['answered'],
                         'right': r['right'], 'percent': percent(r), 'finished': done.get(s.pk, 0),
                         'last_active': last.get(s.pk)})
        subjects = [{'exam': r['attempt__exam'], 'subject': r['attempt__subject'], 'answered': r['answered'],
                     'right': r['right'], 'percent': percent(r)}
                    for r in answers.values('attempt__exam', 'attempt__subject').annotate(
                        answered=Count('id'), right=right).order_by('attempt__exam', 'attempt__subject')]
        topics = [{'exam': r['attempt__exam'], 'subject': r['attempt__subject'], 'topic': r['question__topic'],
                   'answered': r['answered'], 'right': r['right'], 'percent': percent(r)}
                  for r in answers.exclude(question__topic='').values(
                      'attempt__exam', 'attempt__subject', 'question__topic').annotate(answered=Count('id'), right=right)]
        # Weak for the batch: at least 10 answers across the batch and under 50%, weakest first.
        weak = sorted((t for t in topics if t['answered'] >= 10 and t['percent'] < 50), key=lambda t: t['percent'])
        return Response({'batch': {'id': str(batch.pk), 'name': batch.name}, 'students': rows,
                         'subjects': subjects, 'weak_topics': weak[:8]})
