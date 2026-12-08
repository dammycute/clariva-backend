"""Past questions practice for tutorial centres (TUTORIAL_CENTRES_PLAN.md, section 5).

Kept apart from apps.exams on purpose: practice shows answers as you go, exams never do.
"""
from django.conf import settings
from django.db import models

from apps.base.models import BaseUUIDModel

EXAMS = (('waec', 'WAEC'), ('jamb', 'JAMB'), ('neco', 'NECO'))
LETTERS = ('A', 'B', 'C', 'D', 'E')


def figure_url(path):
    """Where a question's picture is fetched from. The database keeps '/practice/...'; the files are in R2."""
    return f'{settings.PRACTICE_FIGURES_URL}{path}' if path and settings.PRACTICE_FIGURES_URL else path


class BankQuestion(BaseUUIDModel):
    """One past question. `school` empty = the shared bank every centre uses; set = a centre's own question."""
    DRAFT, PUBLISHED = 'draft', 'published'

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, null=True, blank=True)
    exam = models.CharField(max_length=10, choices=EXAMS)
    subject = models.CharField(max_length=60)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    number = models.PositiveSmallIntegerField(null=True, blank=True)
    topic = models.CharField(max_length=80, blank=True)
    # Text may hold maths between $...$ (LaTeX), shown with KaTeX on the web.
    text = models.TextField()
    # A reading or gap-fill passage shared by several questions; repeated on each so a question stands alone.
    passage = models.TextField(blank=True)
    options = models.JSONField()            # {"A": "...", "B": "...", ...}
    answer = models.CharField(max_length=1)
    explanation = models.TextField(blank=True)
    figure = models.CharField(max_length=200, blank=True)   # path of a picture served by the web app
    source = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, default=DRAFT,
                              choices=((DRAFT, 'Draft'), (PUBLISHED, 'Published')))
    # Why an imported question is held back (empty when it is fine).
    problem = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('exam', 'subject', 'year', 'number')
        constraints = [
            models.UniqueConstraint(fields=['school', 'exam', 'subject', 'year', 'number'],
                                    name='unique_bank_question'),
            # NULLs never clash in a unique index, so the shared bank needs its own.
            models.UniqueConstraint(fields=['exam', 'subject', 'year', 'number'],
                                    condition=models.Q(school__isnull=True), name='unique_shared_bank_question'),
        ]
        indexes = [models.Index(fields=['exam', 'subject', 'status'])]

    def __str__(self):
        return f'{self.get_exam_display()} {self.subject} {self.year or ""} Q{self.number or "?"}'.replace('  ', ' ')


class PracticeAttempt(BaseUUIDModel):
    YEAR, TOPIC, MOCK = 'year', 'topic', 'mock'
    MODES = ((YEAR, 'By year'), (TOPIC, 'By topic'), (MOCK, 'Timed mock'))

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='practice_attempts')
    exam = models.CharField(max_length=10, choices=EXAMS)
    subject = models.CharField(max_length=60)
    mode = models.CharField(max_length=10, choices=MODES)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    topic = models.CharField(max_length=80, blank=True)
    question_ids = models.JSONField(default=list)          # the order the student sees them in
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)   # mock only
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    score = models.PositiveSmallIntegerField(default=0)
    total = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ('-started_at',)

    def __str__(self):
        return f'{self.student_id} {self.exam} {self.subject} {self.mode}'


class PracticeAnswer(BaseUUIDModel):
    attempt = models.ForeignKey(PracticeAttempt, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey(BankQuestion, on_delete=models.CASCADE)
    choice = models.CharField(max_length=1)
    correct = models.BooleanField(default=False)
    answered_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['attempt', 'question'], name='one_answer_per_question')]


class QuestionReport(BaseUUIDModel):
    """A student or tutor says an answer or explanation looks wrong. The platform team reads these."""
    question = models.ForeignKey(BankQuestion, on_delete=models.CASCADE, related_name='reports')
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    note = models.CharField(max_length=500)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('resolved', '-created_at')
