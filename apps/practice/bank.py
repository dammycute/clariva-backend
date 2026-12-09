"""The shared past-question bank, run by Clarriva's super admin.

Upload a PDF -> questions are read out of it (see pdfparse.py) and saved as DRAFTS. A person then checks each
draft, sets the answer, and publishes it. Nothing from an upload is ever published automatically.
"""
import datetime
import re

from django.conf import settings
from django.db.models import Count, Q
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .importer import SUBJECTS
from .models import LETTERS, BankQuestion, figure_url
from .pdfparse import PdfError, read_pdf

MAX_PDF_BYTES = 25 * 1024 * 1024
UPLOAD_EXAMS = ('waec', 'jamb')


class IsSuperAdmin(permissions.IsAuthenticated):
    def has_permission(self, request, view):
        return super().has_permission(request, view) and getattr(request.user, 'role', None) == 'super_admin'


def save_picture(data, exam, subject, year, number):
    """Put one picture in the public R2 bucket. Returns the path the question keeps, or '' if it cannot."""
    if not all((settings.R2_ACCOUNT_ID, settings.R2_ACCESS_KEY_ID, settings.R2_SECRET_ACCESS_KEY,
                settings.PRACTICE_FIGURES_BUCKET)):
        return ''
    from apps.liveclass.livekit import _r2
    slug = re.sub(r'[^a-z0-9]+', '-', subject.lower()).strip('-')
    key = f'practice/{exam}/{slug}/{year}-q{number}.png'
    _r2().put_object(Bucket=settings.PRACTICE_FIGURES_BUCKET, Key=key, Body=data, ContentType='image/png',
                     CacheControl='public, max-age=31536000')
    return f'/{key}'


def problem_of(question):
    """What stops a question being published. Empty when it is ready."""
    found = []
    if not (question.text or '').strip():
        found.append('no question text')
    options = question.options or {}
    if len(options) < 2 or any(not str(v).strip() for v in options.values()):
        found.append('options must be at least two, none empty')
    if question.answer not in options:
        found.append('answer not set')
    return '; '.join(found)


class BankSerializer(serializers.ModelSerializer):
    figure_url = serializers.SerializerMethodField()

    class Meta:
        model = BankQuestion
        fields = ('id', 'exam', 'subject', 'year', 'number', 'topic', 'text', 'passage', 'options', 'answer',
                  'explanation', 'figure', 'figure_url', 'source', 'status', 'problem')
        read_only_fields = ('id', 'exam', 'subject', 'year', 'number', 'source', 'status', 'problem')

    def get_figure_url(self, obj):
        return figure_url(obj.figure)

    def validate_options(self, value):
        if not isinstance(value, dict) or set(value) - set(LETTERS):
            raise serializers.ValidationError('Options must be letters A to E with their text.')
        return {k: str(v).strip() for k, v in value.items() if str(v).strip()}

    def validate_answer(self, value):
        value = (value or '').upper()
        if value and value not in LETTERS:
            raise serializers.ValidationError('The answer is a letter A to E.')
        return value

    def update(self, instance, validated):
        # Editing a published question that stops being valid puts it back to draft; a draft just updates
        # its list of what is missing.
        instance = super().update(instance, validated)
        instance.problem = problem_of(instance)
        if instance.problem and instance.status == BankQuestion.PUBLISHED:
            instance.status = BankQuestion.DRAFT
        instance.save(update_fields=['problem', 'status', 'updated_at'])
        return instance


class BankViewSet(viewsets.ModelViewSet):
    """The shared bank. `?exam=` `?subject=` `?year=` `?status=` `?search=` filter the list."""
    queryset = BankQuestion.objects.filter(school__isnull=True)
    serializer_class = BankSerializer
    permission_classes = (IsSuperAdmin,)
    http_method_names = ('get', 'patch', 'delete', 'post', 'head', 'options')

    def create(self, request, *args, **kwargs):
        return Response({'detail': 'Use the upload.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def get_queryset(self):
        qs = super().get_queryset().order_by('exam', 'subject', '-year', 'number')
        params = self.request.query_params
        for name in ('exam', 'subject', 'year', 'status'):
            if params.get(name):
                qs = qs.filter(**{name: params[name]})
        if params.get('search'):
            qs = qs.filter(Q(text__icontains=params['search']) | Q(topic__icontains=params['search']))
        return qs

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        question = self.get_object()
        problem = problem_of(question)
        if problem:
            return Response({'detail': f'Not ready: {problem}.'}, status=status.HTTP_400_BAD_REQUEST)
        question.status, question.problem = BankQuestion.PUBLISHED, ''
        question.save(update_fields=['status', 'problem', 'updated_at'])
        return Response(BankSerializer(question).data)

    @action(detail=False, methods=['get'])
    def papers(self, request):
        """One row per exam, subject and year: how many are published and how many are still drafts."""
        rows = (BankQuestion.objects.filter(school__isnull=True).values('exam', 'subject', 'year')
                .annotate(total=Count('id'), drafts=Count('id', filter=Q(status=BankQuestion.DRAFT)))
                .order_by('exam', 'subject', '-year'))
        return Response(list(rows))


class BankUploadView(APIView):
    """POST a PDF with exam, subject and year. Reads it and saves the questions as drafts."""
    permission_classes = (IsSuperAdmin,)
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def post(self, request):
        exam = (request.data.get('exam') or '').lower()
        subject = (request.data.get('subject') or '').strip()
        try:
            year = int(request.data.get('year'))
        except (TypeError, ValueError):
            year = 0
        upload = request.FILES.get('file')
        errors = {}
        if exam not in UPLOAD_EXAMS:
            errors['exam'] = 'Pick JAMB or WAEC.'
        if subject not in SUBJECTS:
            errors['subject'] = 'Pick a subject from the list.'
        if not 1980 <= year <= datetime.date.today().year + 1:
            errors['year'] = 'Enter the exam year.'
        if not upload:
            errors['file'] = 'Choose a PDF file.'
        elif upload.size > MAX_PDF_BYTES:
            errors['file'] = 'This file is too big. The most is 25 MB.'
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)
        data = upload.read()
        if not data.startswith(b'%PDF'):
            return Response({'file': 'This is not a PDF file.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            questions, notes = read_pdf(data)
        except PdfError as error:
            return Response({'file': str(error)}, status=status.HTTP_400_BAD_REQUEST)
        if not questions:
            return Response({'file': 'No questions were found. This works only for PDFs with real text '
                                     '(not scans), numbered 1, 2, 3 with options A, B, C, D.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(self._save(questions, notes, exam, subject, year, upload.name[:200]))

    @staticmethod
    def _save(questions, notes, exam, subject, year, source):
        report = {'found': len(questions), 'saved': 0, 'kept_published': 0, 'with_picture': 0,
                  'pictures_lost': 0, 'answer_key': notes['answer_key'],
                  'skipped_no_options': notes['skipped_no_options']}
        published = set(BankQuestion.objects.filter(
            school__isnull=True, exam=exam, subject=subject, year=year, status=BankQuestion.PUBLISHED
        ).values_list('number', flat=True))
        for item in questions:
            if item['number'] in published:          # a checked question is never overwritten by an upload
                report['kept_published'] += 1
                continue
            figure, problems = '', list(item['problems'])
            if item['figure']:
                try:
                    figure = save_picture(item['figure'], exam, subject, year, item['number'])
                except Exception:
                    figure = ''
                if figure:
                    report['with_picture'] += 1
                else:
                    report['pictures_lost'] += 1
                    problems.append('picture could not be saved')
            BankQuestion.objects.update_or_create(
                school=None, exam=exam, subject=subject, year=year, number=item['number'],
                defaults={'text': item['text'], 'options': item['options'], 'answer': item['answer'],
                          'figure': figure, 'source': source, 'status': BankQuestion.DRAFT,
                          'problem': '; '.join(problems)[:300]})
            report['saved'] += 1
        return report
