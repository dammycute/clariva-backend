"""Load past questions from our JSON files into the bank, with the checks from the plan (section 5).

A file holds one paper:

    {"exam": "waec", "subject": "Mathematics", "year": 2010, "source": "<pdf name>",
     "questions": [{"number": 1, "text": "...", "options": {"A": "...", ...}, "answer": "D",
                    "explanation": "...", "topic": "Indices", "figure": "/practice/...png",
                    "check": "optional note: why this one needs a person to look at it"}]}

A question with a problem is saved as a draft with the reason, never published. Loading a file again
updates the same questions (matched by exam, subject, year and number), so fixes can be re-imported.
"""
import json

from django.db import transaction

from .models import EXAMS, LETTERS, BankQuestion
from .syllabus import topics_of

SUBJECTS = {
    'Mathematics', 'Further Mathematics', 'English Language', 'Use of English', 'Physics', 'Chemistry',
    'Biology', 'Economics', 'Government', 'Literature in English', 'Geography', 'Commerce',
    'Financial Accounting', 'Christian Religious Studies', 'Islamic Religious Studies', 'Agricultural Science',
    'Civic Education', 'Computer Studies', 'History', 'Yoruba', 'Igbo', 'Hausa', 'French',
    'Animal Husbandry', 'Book-keeping', 'Data Processing', 'Marketing',
}


def problems_of(item, exam, subject, seen):
    """What is wrong with one question, as short reasons. Empty when it can be published."""
    found = []
    if exam not in dict(EXAMS):
        found.append(f'unknown exam {exam!r}')
    if subject not in SUBJECTS:
        found.append(f'unknown subject {subject!r}')
    number = item.get('number')
    if number in seen:
        found.append('question number used twice')
    if not str(item.get('text') or '').strip():
        found.append('no question text')
    syllabus = topics_of(exam, subject)
    if syllabus and item.get('topic') not in syllabus:
        found.append(f'topic {item.get("topic")!r} is not in the syllabus')
    options = item.get('options') or {}
    if len(options) < 2 or any(k not in LETTERS or not str(v).strip() for k, v in options.items()):
        found.append('options must be A to E, at least two, none empty')
    if item.get('answer') not in options:
        found.append('answer is not one of the options')
    if not str(item.get('explanation') or '').strip():
        found.append('no explanation')
    if item.get('check'):
        found.append(f'check: {item["check"]}')
    return found


@transaction.atomic
def import_paper(paper, school=None):
    """Save one paper (a dict in the file format). Returns counts and the questions held back."""
    exam, subject, year = paper.get('exam', ''), paper.get('subject', ''), paper.get('year')
    source = paper.get('source', '')
    report = {'created': 0, 'updated': 0, 'published': 0, 'held': []}
    seen = set()
    for item in paper.get('questions', []):
        problems = problems_of(item, exam, subject, seen)
        seen.add(item.get('number'))
        if 'question number used twice' in problems:
            report['held'].append((item.get('number'), 'question number used twice (skipped)'))
            continue
        problem = '; '.join(problems)[:300]
        values = {
            'topic': (item.get('topic') or '')[:80], 'text': str(item.get('text') or '').strip(),
            'passage': str(item.get('passage') or '').strip(),
            'options': item.get('options') or {}, 'answer': str(item.get('answer') or '')[:1],
            'explanation': str(item.get('explanation') or '').strip(), 'figure': item.get('figure') or '',
            'source': source[:200], 'problem': problem,
            'status': BankQuestion.DRAFT if problem else BankQuestion.PUBLISHED,
        }
        _, created = BankQuestion.objects.update_or_create(
            school=school, exam=exam, subject=subject, year=year, number=item.get('number'), defaults=values)
        report['created' if created else 'updated'] += 1
        if problem:
            report['held'].append((item.get('number'), problem))
        else:
            report['published'] += 1
    return report


def import_file(path, school=None):
    with open(path, encoding='utf-8') as f:
        return import_paper(json.load(f), school)
