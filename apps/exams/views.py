import io
import random
import hashlib
import zipfile
from xml.etree import ElementTree
from datetime import timedelta
from rest_framework import serializers, viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser
from django.conf import settings
from django.db import transaction
from django.db.models import Avg, Sum, Count, Q
from django.http import FileResponse
from django.utils import timezone
from decimal import Decimal
from apps.mixins import SchoolFilterMixin
from apps.accounts.models import User
from apps.classes.models import Class
from . import cbt
from .models import (
    Subject, StudentSubject,
    Exam, Question, ExamSession, ExamAnswer,
)
from .parsers import parse_question_docx
from apps.grades.access import may_enter_marks

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

from apps.permissions import ADMIN_ROLES, STAFF_WRITE_ROLES

STAFF_ROLES = {'school_admin', 'admin_officer', 'principal', 'teacher', 'bursary', 'super_admin'}

class IsStaffOrReadOnly(permissions.IsAuthenticated):
    """Admins and teachers may write; everyone else is read-only. Teachers are limited to their own subjects in the views."""
    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return True
        return getattr(request.user, 'role', None) in STAFF_WRITE_ROLES


# ─── Subjects ────────────────────────────────────────────────────

class SubjectSerializer(serializers.ModelSerializer):
    class_name = serializers.SerializerMethodField()
    teacher_name = serializers.SerializerMethodField()
    grading_mode_label = serializers.SerializerMethodField()

    class Meta:
        model = Subject
        fields = '__all__'
        read_only_fields = ('school',)

    def get_grading_mode_label(self, obj):
        return dict(Subject._meta.get_field('grading_mode').choices).get(obj.grading_mode, obj.grading_mode)

    def get_class_name(self, obj):
        return obj.year_group or 'All'

    def get_teacher_name(self, obj):
        return obj.teacher.get_full_name() if obj.teacher else None


class SubjectViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Subject.objects.all()
    serializer_class = SubjectSerializer
    # Only admin roles write subjects. A teacher who could change a subject's `teacher`
    # field could make themselves its teacher and then enter its marks.
    write_roles = ADMIN_ROLES

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        year_group = self.request.query_params.get('year_group')
        teacher_id = self.request.query_params.get('teacher_id')

        if teacher_id == 'me' and user.role == 'teacher':
            from apps.teaching import subjects_taught_by
            qs = qs.filter(pk__in=subjects_taught_by(user).values('pk'))
        elif teacher_id:
            qs = qs.filter(teacher_id=teacher_id)

        if year_group:
            qs = qs.filter(year_group=year_group)
        return qs


# ─── Student Subject Enrollment ──────────────────────────────────

class StudentSubjectSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()

    class Meta:
        model = StudentSubject
        fields = '__all__'
        read_only_fields = ('school',)

    def get_student_name(self, obj):
        return obj.student.get_full_name() if obj.student else None

    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else None

    def validate(self, attrs):
        user = getattr(self.context.get('request'), 'user', None)
        instance = self.instance
        student = attrs.get('student', getattr(instance, 'student', None))
        subject = attrs.get('subject', getattr(instance, 'subject', None))

        if student is None or subject is None:
            raise serializers.ValidationError('A student and a subject are required.')
        school_id = getattr(user, 'school_id', None)
        if school_id and (student.school_id != school_id or subject.school_id != school_id):
            raise serializers.ValidationError(
                'Choose a student and a subject from your own school.'
            )
        if getattr(student, 'role', None) != 'student':
            raise serializers.ValidationError({'student': 'Choose a student account.'})
        if subject.school_id != student.school_id:
            raise serializers.ValidationError({'subject': 'That subject is not part of this school.'})

        if getattr(user, 'role', None) not in ADMIN_ROLES:
            if getattr(user, 'role', None) != 'teacher' or not may_enter_marks(
                user, subject, student=student,
            ):
                raise PermissionDenied('You do not teach this subject or class.')
        return attrs


class StudentSubjectViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = StudentSubject.objects.select_related('student', 'subject').all()
    serializer_class = StudentSubjectSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)

    def perform_destroy(self, instance):
        user = self.request.user
        role = getattr(user, 'role', None)
        if role not in ADMIN_ROLES and not (
            role == 'teacher' and may_enter_marks(user, instance.subject, student=instance.student)
        ):
            raise PermissionDenied('You do not teach this subject or class.')
        return super().perform_destroy(instance)

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.role == 'student':
            qs = qs.filter(student=self.request.user)
        student_id = self.request.query_params.get('student_id')
        subject_id = self.request.query_params.get('subject_id')
        if student_id:
            qs = qs.filter(student_id=student_id)
        if subject_id:
            qs = qs.filter(subject_id=subject_id)
        return qs


# ─── DOCX helpers ─────────────────────────────────────────────────

def _apply_document_metadata(exam, meta, school):
    """Set the exam up from the paper's own header.

    The teacher uploads a paper titled "SS1 Mathematics First Term Examination" with
    DURATION and PASS MARK lines; the exam takes those details instead of making the
    teacher retype them.
    """
    from apps.classes.models import Class

    applied, fields = {}, []
    title = (meta.get('title') or '').strip()
    if title and title != exam.title:
        exam.title = title[:255]
        fields.append('title')
        applied['title'] = exam.title
    duration = meta.get('duration_mins')
    if duration and duration != exam.duration_mins:
        exam.duration_mins = duration
        fields.append('duration_mins')
        applied['duration_mins'] = duration
    pass_mark = meta.get('pass_mark')
    if pass_mark is not None and 0 <= pass_mark <= 100 and pass_mark != exam.pass_mark:
        exam.pass_mark = pass_mark
        fields.append('pass_mark')
        applied['pass_mark'] = pass_mark
    instructions = (meta.get('instructions') or '').strip()
    if instructions and instructions != (exam.instructions or ''):
        exam.instructions = instructions
        fields.append('instructions')
        applied['instructions'] = instructions
    class_name = (meta.get('class_group') or '').strip()
    if class_name and school is not None:
        match = Class.objects.filter(school=school, name__iexact=class_name).first()
        if match and exam.class_group_id != match.pk:
            exam.class_group = match
            fields.append('class_group')
            applied['class_group'] = match.name
    if fields:
        exam.save(update_fields=fields)
    return applied


def _make_docx_bytes(paragraphs: list[tuple[str, bool]]) -> bytes:
    """
    Build a minimal DOCX file in memory.
    Each tuple is (text, is_bold).
    """
    root = ElementTree.Element(f'{{{W_NS}}}document')
    body = ElementTree.SubElement(root, f'{{{W_NS}}}body')

    for text, bold in paragraphs:
        p = ElementTree.SubElement(body, f'{{{W_NS}}}p')
        pPr = ElementTree.SubElement(p, f'{{{W_NS}}}pPr')
        if bold:
            pStyle = ElementTree.SubElement(pPr, f'{{{W_NS}}}pStyle')
            pStyle.set(f'{{{W_NS}}}val', 'Heading1')
        r = ElementTree.SubElement(p, f'{{{W_NS}}}r')
        rPr = ElementTree.SubElement(r, f'{{{W_NS}}}rPr')
        if bold:
            b = ElementTree.SubElement(rPr, f'{{{W_NS}}}b')
        t = ElementTree.SubElement(r, f'{{{W_NS}}}t')
        t.text = text

    xml_bytes = ElementTree.tostring(root, xml_declaration=True, encoding='UTF-8')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', _CONTENT_TYPES)
        zf.writestr('_rels/.rels', _RELS)
        zf.writestr('word/_rels/document.xml.rels', _DOC_RELS)
        zf.writestr('word/document.xml', xml_bytes)
    return buf.getvalue()


_CONTENT_TYPES = b"""\
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS = b"""\
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_DOC_RELS = b"""\
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>"""


# ─── Exam / CBT ──────────────────────────────────────────────────

GRADED_COMPONENTS = ('ca1', 'ca2', 'assignment', 'exam')


def _manages_subject(user, subject) -> bool:
    """Admins manage every subject. A teacher manages only the subjects they teach."""
    if user.role in ADMIN_ROLES:
        return True
    from apps.teaching import teaches
    return user.role == 'teacher' and teaches(user, subject)


def _check_can_manage(user, exam):
    """Raise unless this user may change this exam."""
    if user.role != 'super_admin' and exam.school_id != user.school_id:
        raise PermissionDenied('This exam belongs to another school.')
    if not _manages_subject(user, exam.subject):
        raise PermissionDenied('You can only change exams for the subjects you teach.')


def _ensure_no_attempts(exam):
    """Questions are the marking key. Once a student has started, they stay as they are."""
    if ExamSession.objects.filter(exam=exam).exists():
        raise ValidationError({
            'error': 'Students have already started this exam, so questions cannot be added or removed. '
                     'Duplicate the exam to make a changed copy.'
        })


COMPONENT_NAMES = {'ca1': 'Test 1', 'ca2': 'Test 2', 'assignment': 'Assignment', 'exam': 'Exam'}


def _overlaps(a, b):
    return all((a.start_time, a.end_time, b.start_time, b.end_time)) and a.start_time < b.end_time and b.start_time < a.end_time


def publish_check(exam, user):
    """Everything the publish page shows. `blocking` stops publishing; `warnings` do not."""
    from apps.students.models import StudentProfile
    from apps.teaching import exam_class_problem
    classes = list(exam.classes.all()) or ([exam.class_group] if exam.class_group_id else [])
    questions = list(Question.objects.filter(exam=exam))
    total = sum(q.mark or 0 for q in questions)
    blocking, warnings = [], []
    if not questions:
        blocking.append('Add at least one question.')
    if not classes:
        blocking.append('Choose which classes this is for.')
    if exam.subject is None:
        blocking.append('Choose a subject.')
    elif classes:
        problem = exam_class_problem(user, exam.subject, classes)
        if problem:
            blocking.append(problem)
    for q in questions:
        if q.question_type == 'mcq' and not (q.options or []):
            blocking.append('A multiple-choice question has no options.')
            break
    if exam.start_time and exam.end_time:
        window = (exam.end_time - exam.start_time).total_seconds() / 60
        if window < exam.duration_mins:
            warnings.append(f'It is open for {int(window)} minutes but students are given {exam.duration_mins}. Some will be stopped early.')
    clashes = []
    others = Exam.objects.filter(school=exam.school, status__in=('draft', 'published')).exclude(pk=exam.pk)
    for other in others.prefetch_related('classes'):
        shared = {c.name for c in (list(other.classes.all()) or ([other.class_group] if other.class_group_id else []))} & {c.name for c in classes}
        if shared and _overlaps(exam, other):
            clashes.append({'title': other.title, 'classes': sorted(shared)})
    for clash in clashes:
        warnings.append(f"{', '.join(clash['classes'])} also has \"{clash['title']}\" at the same time.")
    students = StudentProfile.objects.filter(school=exam.school, class_group__in=classes).count() if classes else 0
    graded = exam.component in GRADED_COMPONENTS
    return {
        'title': exam.title, 'status': exam.status,
        'subject': exam.subject.name if exam.subject else None,
        'classes': [c.name for c in classes], 'students': students,
        'questions': len(questions), 'total_marks': total,
        'duration_mins': exam.duration_mins, 'start_time': exam.start_time, 'end_time': exam.end_time,
        'component': exam.component, 'counts_as': COMPONENT_NAMES.get(exam.component) if graded else None,
        'scores': 'held until you release them' if exam.release_mode == 'on_release' else 'shown to students right after they finish',
        'blocking': blocking, 'warnings': warnings, 'can_publish': not blocking and exam.status == 'draft',
    }


def exam_rule_problems(school):
    """Every exam of this school whose classes do not take its subject, or that has no subject. The
    old data is not changed or hidden; this only lists it so an admin can fix it."""
    from apps.teaching import class_takes_subject
    rows = []
    exams = Exam.objects.filter(school=school).exclude(status='archived').select_related('subject').prefetch_related('classes')
    for exam in exams:
        classes = list(exam.classes.all()) or ([exam.class_group] if exam.class_group_id else [])
        if exam.subject is None:
            rows.append({'id': str(exam.id), 'title': exam.title, 'status': exam.status, 'problem': 'It has no subject.'})
            continue
        wrong = [c.name for c in classes if not class_takes_subject(c, exam.subject)]
        if wrong:
            rows.append({'id': str(exam.id), 'title': exam.title, 'status': exam.status,
                         'problem': f"{', '.join(wrong)} does not take {exam.subject.name}."})
    return rows


class ExamSerializer(serializers.ModelSerializer):
    subject_name = serializers.SerializerMethodField()
    class_name = serializers.SerializerMethodField()
    class_names = serializers.SerializerMethodField()
    classes = serializers.PrimaryKeyRelatedField(many=True, queryset=Class.objects.all(), required=False)
    question_count = serializers.SerializerMethodField()
    total_marks = serializers.SerializerMethodField()
    is_open = serializers.SerializerMethodField()
    my_status = serializers.SerializerMethodField()
    my_result = serializers.SerializerMethodField()

    class Meta:
        model = Exam
        fields = '__all__'
        read_only_fields = ('school', 'results_released', 'results_released_at', 'closed_at')

    # -- computed fields --
    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else None

    def _class_list(self, obj):
        classes = list(obj.classes.all())
        if not classes and obj.class_group:
            classes = [obj.class_group]
        return classes

    def get_class_names(self, obj):
        return [c.name for c in self._class_list(obj)]

    def get_class_name(self, obj):
        names = self.get_class_names(obj)
        return ', '.join(names) if names else None

    def get_question_count(self, obj):
        annotated = getattr(obj, 'n_questions', None)
        return annotated if annotated is not None else obj.question_set.count()

    def get_total_marks(self, obj):
        annotated = getattr(obj, 'n_marks', None)
        if annotated is not None:
            return annotated
        return obj.question_set.aggregate(total=Sum('mark'))['total'] or 0

    def get_is_open(self, obj):
        return cbt.exam_is_open(obj)

    def get_my_status(self, obj):
        """For a student: not_started, in_progress or submitted."""
        mine = self.context.get('my_sessions')
        if mine is None:
            return None
        status_ = mine.get(obj.id)
        return {'active': 'in_progress', 'submitted': 'submitted'}.get(status_, 'not_started')

    def get_my_result(self, obj):
        results = self.context.get('my_results')
        return results.get(obj.id) if results is not None else None

    # -- checks --
    def validate_status(self, value):
        value = {'ongoing': 'published', 'completed': 'closed'}.get(value, value)
        if value not in Exam.STATUS_CHOICES:
            raise serializers.ValidationError('Status must be draft, published, closed or archived.')
        return value

    def validate_duration_mins(self, value):
        if value is None or value < 1:
            raise serializers.ValidationError('Duration must be at least 1 minute.')
        return value

    def validate(self, attrs):
        user = self.context['request'].user
        instance = self.instance

        classes = attrs.get('classes')
        for c in classes or []:
            if c.school_id != user.school_id:
                raise serializers.ValidationError({'classes': 'Choose classes from your own school.'})
        subject = attrs.get('subject')
        if subject is not None and subject.school_id != user.school_id:
            raise serializers.ValidationError({'subject': 'Choose a subject from your own school.'})

        # Plan S13: the classes must take the subject, and a teacher must teach them. Checked when the
        # subject or classes change, or when the exam is published, so an old exam that breaks the rule
        # can still have its title or time edited.
        publishing_now = attrs.get('status') == 'published' and (instance is None or instance.status != 'published')
        if 'subject' in attrs or 'classes' in attrs or publishing_now:
            chosen_subject = attrs.get('subject', getattr(instance, 'subject', None))
            if 'classes' in attrs:
                chosen_classes = list(attrs['classes'])
            elif instance is not None:
                chosen_classes = list(instance.classes.all()) or ([instance.class_group] if instance.class_group_id else [])
            else:
                chosen_classes = []
            if chosen_subject is not None:
                from apps.teaching import exam_class_problem
                problem = exam_class_problem(user, chosen_subject, chosen_classes)
                if problem:
                    raise serializers.ValidationError({'classes': problem})

        start = attrs.get('start_time', getattr(instance, 'start_time', None))
        end = attrs.get('end_time', getattr(instance, 'end_time', None))
        if start and end and end <= start:
            raise serializers.ValidationError({'end_time': 'The end time must be after the start time.'})

        component = attrs.get('component', getattr(instance, 'component', None))
        if component in GRADED_COMPONENTS and not (attrs.get('subject') or getattr(instance, 'subject', None)):
            raise serializers.ValidationError({'subject': 'Choose a subject so the marks can go to the grade book.'})
        if instance and 'component' in attrs and attrs['component'] != instance.component                 and ExamSession.objects.filter(exam=instance).exists():
            raise serializers.ValidationError(
                {'component': 'Students have already started this exam, so what it counts as cannot change.'})

        new_status = attrs.get('status', instance.status if instance else 'draft')
        publishing = new_status == 'published' and (instance is None or instance.status != 'published')
        if publishing:
            if instance is None:
                raise serializers.ValidationError({'status': 'Add questions first. Save the exam as a draft, then publish.'})
            if not Question.objects.filter(exam=instance).exists():
                raise serializers.ValidationError({'status': 'Add at least one question before publishing.'})
            class_list = classes if classes is not None else list(instance.classes.all())
            if not class_list and not instance.class_group_id and not attrs.get('class_group'):
                raise serializers.ValidationError({'classes': 'Choose which classes this exam is for before publishing.'})
            if not (attrs.get('subject') or instance.subject_id):
                raise serializers.ValidationError({'subject': 'Choose a subject before publishing.'})
            if any(not (q.options or []) for q in Question.objects.filter(exam=instance, question_type='mcq')):
                raise serializers.ValidationError({'status': 'A multiple-choice question has no options.'})
        return attrs

    def _sync_legacy_class(self, instance, validated):
        """Keep the older single class field pointing at the first chosen class."""
        if 'classes' in validated:
            first = instance.classes.order_by('name').first()
            if instance.class_group_id != (first.pk if first else None):
                instance.class_group = first
                instance.save(update_fields=['class_group'])

    def create(self, validated_data):
        if 'release_mode' not in validated_data and validated_data.get('component') in GRADED_COMPONENTS:
            validated_data['release_mode'] = 'on_release'
        if validated_data.get('component') in GRADED_COMPONENTS:
            school = self.context['request'].user.school
            validated_data.setdefault('term', None)
            validated_data['term'] = validated_data['term'] or school.current_term
            validated_data['academic_year'] = validated_data.get('academic_year') or school.current_academic_year
        instance = super().create(validated_data)
        self._sync_legacy_class(instance, validated_data)
        return instance

    def update(self, instance, validated_data):
        school = self.context['request'].user.school
        if validated_data.get('component', instance.component) in GRADED_COMPONENTS:
            if not (validated_data.get('term') or instance.term):
                validated_data['term'] = school.current_term
            if not (validated_data.get('academic_year') or instance.academic_year):
                validated_data['academic_year'] = school.current_academic_year
        instance = super().update(instance, validated_data)
        self._sync_legacy_class(instance, validated_data)
        return instance


def _question_payload(exam, session):
    """Questions as a student sees them: no answer key, in this attempt's order."""
    questions = list(Question.objects.filter(exam=exam).order_by('order', 'created_at'))
    if session.question_order:
        order_map = {str(qid): i for i, qid in enumerate(session.question_order)}
        questions.sort(key=lambda q: order_map.get(str(q.id), 999))
    data = []
    for q in questions:
        opts = q.options
        if exam.shuffle_options and opts:
            shuffled = opts[:]
            random.Random(str(session.id)).shuffle(shuffled)
            opts = shuffled
        data.append({
            'id': str(q.id),
            'body': q.body,
            'question_type': q.question_type,
            'options': opts,
            'difficulty': q.difficulty,
            'mark': q.mark,
            'topic': q.topic,
            'image_url': q.image_url,
            'section': q.section,
        })
    return data


def _saved_answers(session):
    return {str(a.question_id): a.answer for a in session.saved_answers.all()}


def _result_payload(session):
    """What a student is told after submitting. Scores stay hidden while results are held."""
    exam = session.exam
    base = {'submitted': True, 'late_submission': session.late_submission, 'auto_submitted': session.auto_submitted}
    if not cbt.results_visible(exam):
        return {**base, 'held': True,
                'message': 'Your answers are saved. Your teacher will release the results.'}
    total = session.total_marks or 0
    result = {**base, 'held': False,
              'score': float(session.score or 0), 'total_marks': float(total),
              'passed': bool(session.passed),
              'percentage': round((session.score or 0) / total * 100) if total else 0,
              'review': exam.show_explanations}
    if exam.format == 'jamb':
        rows, score, out_of = cbt.section_scores(session)
        result['sections'] = rows
        result['jamb_score'] = score
        result['jamb_out_of'] = out_of
    return result


class ExamViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Exam.objects.all()
    serializer_class = ExamSerializer

    WRITE_ACTIONS = {'create', 'update', 'partial_update', 'destroy', 'upload_questions',
                     'question_template', 'duplicate', 'close', 'release', 'copy_questions'}

    def get_permissions(self):
        if self.action in self.WRITE_ACTIONS:
            return [IsStaffOrReadOnly()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        qs = (qs.select_related('subject', 'class_group')
                .prefetch_related('classes')
                .annotate(n_questions=Count('question', distinct=True),
                          n_marks=Sum('question__mark')))

        if user.role == 'teacher':
            from apps.teaching import subjects_taught_by
            qs = qs.filter(subject_id__in=subjects_taught_by(user).values('pk'))
        elif user.role == 'student':
            # Students see only published or closed exams made for their class.
            candidates = qs.filter(status__in=('published', 'closed'))
            if getattr(settings, 'HUB_MODE', False):
                # On the exam hub a PIN opens one exam: the one it was printed for.
                token = self.request.auth
                hub_exam = token.get('hub_exam') if token is not None and hasattr(token, 'get') else None
                candidates = candidates.filter(id=hub_exam) if hub_exam else candidates.none()
            ids = [e.id for e in candidates if cbt.student_may_sit(e, user)]
            qs = qs.filter(id__in=ids)
        elif user.role not in ADMIN_ROLES:
            return qs.none()            # parents, the bursar and any role added later

        params = self.request.query_params
        if params.get('status'):
            qs = qs.filter(status=params['status'])
        if params.get('subject'):
            qs = qs.filter(subject_id=params['subject'])
        return qs.order_by('-created_at')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        if user.is_authenticated and user.role == 'student':
            mine = list(ExamSession.objects.filter(student=user).select_related('exam'))
            ctx['my_sessions'] = {s.exam_id: s.status for s in mine}
            # A student's own score, only once results are visible for that exam.
            ctx['my_results'] = {
                s.exam_id: {'score': s.score, 'total_marks': s.total_marks, 'passed': s.passed}
                for s in mine if s.status == 'submitted' and cbt.results_visible(s.exam)
            }
        return ctx

    # -- who may change what --
    def perform_create(self, serializer):
        user = self.request.user
        subject = serializer.validated_data.get('subject')
        if user.role == 'teacher' and not _manages_subject(user, subject):
            raise PermissionDenied('Choose one of the subjects you teach.')
        return super().perform_create(serializer)

    def perform_update(self, serializer):
        user = self.request.user
        _check_can_manage(user, serializer.instance)
        new_subject = serializer.validated_data.get('subject')
        if new_subject is not None and not _manages_subject(user, new_subject):
            raise PermissionDenied('Choose one of the subjects you teach.')
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_can_manage(self.request.user, instance)
        if ExamSession.objects.filter(exam=instance).exists():
            raise ValidationError({'error': 'Students have taken this exam. Archive it instead of deleting it.'})
        return super().perform_destroy(instance)

    @action(detail=False, methods=['get'])
    def choices(self, request):
        """Step 1 of making an exam: the subjects this person may set one for, each with the classes
        that take it (and, for a teacher, that they teach it in). Nothing else is offered."""
        user = request.user
        if user.role not in STAFF_WRITE_ROLES:
            raise PermissionDenied('Only staff can set tests and assignments.')
        from apps.teaching import classes_taking_subject, teaches
        subjects = Subject.objects.filter(school_id=user.school_id).order_by('year_group', 'name')
        rows = []
        for subject in subjects:
            classes = classes_taking_subject(subject)
            if user.role == 'teacher':
                classes = [c for c in classes if teaches(user, subject, c)]
            if classes:
                rows.append({'subject': str(subject.id), 'name': subject.name, 'year_group': subject.year_group,
                             'classes': [{'id': str(c.id), 'name': c.name} for c in sorted(classes, key=lambda c: c.name)]})
        return Response(rows)

    @action(detail=True, methods=['get'])
    def publish_check(self, request, pk=None):
        """The last page before publishing: what students will see, and what is wrong or worth knowing."""
        exam = self.get_object()
        _check_can_manage(request.user, exam)
        return Response(publish_check(exam, request.user))

    @action(detail=False, methods=['get'])
    def rule_problems(self, request):
        """Exams already saved that break the class rules (plan S13). Admins only; nothing is changed."""
        if request.user.role not in ADMIN_ROLES:
            raise PermissionDenied('Only school admins can see this.')
        return Response(exam_rule_problems(request.user.school))

    # -- student: start or resume --
    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        exam = self.get_object()
        student = request.user

        if student.role != 'student':
            return Response({'error': 'Only students can start an exam.'}, status=status.HTTP_403_FORBIDDEN)
        if not cbt.student_may_sit(exam, student):
            return Response({'error': 'This exam is not for your class.'}, status=status.HTTP_403_FORBIDDEN)
        if exam.status != 'published':
            return Response({'error': 'Exam is not available. It must be published.'},
                            status=status.HTTP_403_FORBIDDEN)
        if not getattr(settings, 'HUB_MODE', False):
            from apps.hub.pins import is_offline
            if is_offline(exam):
                return Response({'error': "This exam is sat on the school's exam hub, not online. "
                                          'Use your exam slip at school.'}, status=status.HTTP_403_FORBIDDEN)

        now = timezone.now()
        if exam.start_time and now < exam.start_time:
            return Response(
                {'error': f'This exam has not started yet. It opens at {exam.start_time.strftime("%d %b %Y %H:%M")}.'},
                status=status.HTTP_403_FORBIDDEN)

        # Finish any attempt of this student that ran out of time.
        cbt.close_overdue_sessions(exam=exam, student=student)

        existing = ExamSession.objects.filter(exam=exam, student=student).first()
        if existing is None and exam.end_time and now > exam.end_time:
            return Response({'error': 'The exam window has closed.'}, status=status.HTTP_403_FORBIDDEN)

        # get_or_create keeps a double click from making two attempts.
        session, created = ExamSession.objects.get_or_create(
            exam=exam, student=student,
            defaults={'school': student.school, 'started_at': now, 'status': 'active',
                      'deadline': cbt.attempt_deadline(exam, now)},
        )
        if session.status == 'submitted':
            message = ('Your time ran out and your answers were submitted.' if session.auto_submitted
                       else 'You have already submitted this exam.')
            return Response({'error': message, 'already_submitted': True}, status=status.HTTP_403_FORBIDDEN)

        if created and exam.shuffle_questions:
            q_ids = [str(qid) for qid in Question.objects.filter(exam=exam).values_list('id', flat=True)]
            random.shuffle(q_ids)
            session.question_order = q_ids
            session.save(update_fields=['question_order'])

        return Response({
            'session_id': str(session.id),
            'time_remaining': cbt.seconds_left(session, now if created else None),
            'questions': _question_payload(exam, session),
            'saved_answers': _saved_answers(session),
        })

    @action(detail=True, methods=['get'])
    def questions(self, request, pk=None):
        exam = self.get_object()
        if request.user.role != 'student':
            return Response({'error': 'Only students can access exam questions.'}, status=status.HTTP_403_FORBIDDEN)
        session = ExamSession.objects.filter(exam=exam, student=request.user, status='active').first()
        if not session:
            return Response({'error': 'No active session. Start the exam first.'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'questions': _question_payload(exam, session), 'saved_answers': _saved_answers(session)})

    # -- staff: copy, close, release --
    @action(detail=True, methods=['post'])
    def duplicate(self, request, pk=None):
        """Clone an exam and all its questions into a new draft."""
        original = self.get_object()
        _check_can_manage(request.user, original)

        # "Copy for another class": the same rules as making an exam apply to the classes chosen.
        chosen = None
        if request.data.get('classes') is not None:
            ids = request.data.get('classes') or []
            chosen = list(Class.objects.filter(school_id=original.school_id, pk__in=ids))
            if not chosen or len(chosen) != len(set(map(str, ids))):
                raise ValidationError({'classes': 'Choose classes from your own school.'})
            if original.subject is not None:
                from apps.teaching import exam_class_problem
                problem = exam_class_problem(request.user, original.subject, chosen)
                if problem:
                    raise ValidationError({'classes': problem})

        new_exam = Exam.objects.create(
            school=original.school,
            title=f'Copy of {original.title}',
            subject=original.subject,
            class_group=original.class_group,
            duration_mins=original.duration_mins,
            pass_mark=original.pass_mark,
            instructions=original.instructions,
            component=original.component,
            term=original.term,
            academic_year=original.academic_year,
            release_mode=original.release_mode,
            shuffle_questions=original.shuffle_questions,
            shuffle_options=original.shuffle_options,
            time_limit_enforced=original.time_limit_enforced,
            format=original.format,
            calculator=original.calculator,
            show_explanations=original.show_explanations,
            status='draft',
        )
        new_exam.classes.set(chosen if chosen is not None else original.classes.all())
        if chosen:
            new_exam.class_group = sorted(chosen, key=lambda c: c.name)[0]
            new_exam.save(update_fields=['class_group'])
        for q in Question.objects.filter(exam=original):
            Question.objects.create(
                school=original.school, exam=new_exam, body=q.body, image_url=q.image_url,
                question_type=q.question_type, options=q.options, correct_answer=q.correct_answer,
                accepted_answers=q.accepted_answers, topic=q.topic, difficulty=q.difficulty,
                mark=q.mark, order=q.order, explanation=q.explanation, section=q.section,
            )
        return Response(self.get_serializer(new_exam).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def copy_questions(self, request, pk=None):
        """Copy questions from another exam in this school into this exam."""
        target = self.get_object()
        _check_can_manage(request.user, target)
        _ensure_no_attempts(target)
        source = self.get_queryset().filter(pk=request.data.get('source_exam')).first()
        if source is None:
            return Response({'error': 'Choose an exam to copy questions from.'}, status=status.HTTP_400_BAD_REQUEST)
        if source.pk == target.pk:
            return Response({'error': 'Choose a different exam.'}, status=status.HTTP_400_BAD_REQUEST)
        questions = Question.objects.filter(exam=source)
        wanted = request.data.get('question_ids')
        if wanted:
            questions = questions.filter(id__in=wanted)
        start_order = Question.objects.filter(exam=target).count()
        created = 0
        for i, q in enumerate(questions.order_by('order', 'created_at'), start=1):
            Question.objects.create(
                school=target.school, exam=target, body=q.body, image_url=q.image_url,
                question_type=q.question_type, options=q.options, correct_answer=q.correct_answer,
                accepted_answers=q.accepted_answers, topic=q.topic, difficulty=q.difficulty,
                mark=q.mark, order=start_order + i, explanation=q.explanation, section=q.section,
            )
            created += 1
        return Response({'created': created})

    @action(detail=True, methods=['post'])
    def add_from_bank(self, request, pk=None):
        """Tutorial centres: copy past questions (with their explanations) from the practice bank.

        Body: exam ("waec"/"jamb"/"neco"), subject, and either year (that whole paper, in order) or topic,
        plus count (picked at random; default 40) and section (the subject's name in a JAMB mock)."""
        from apps.practice.models import BankQuestion, figure_url
        from apps.schools.centres import is_centre

        exam = self.get_object()
        _check_can_manage(request.user, exam)
        _ensure_no_attempts(exam)
        if not is_centre(request.user.school):
            raise PermissionDenied('Past questions are for tutorial centres.')
        pool = BankQuestion.objects.filter(
            Q(school__isnull=True) | Q(school_id=request.user.school_id), status=BankQuestion.PUBLISHED,
            exam=str(request.data.get('exam') or ''), subject=str(request.data.get('subject') or ''))
        try:
            count = max(1, min(int(request.data.get('count') or 40), 200))
        except (TypeError, ValueError):
            count = 40
        year, topic = request.data.get('year'), str(request.data.get('topic') or '')
        if year:
            chosen = list(pool.filter(year=year).order_by('number')[:count])
        else:
            if topic:
                pool = pool.filter(topic=topic)
            ids = list(pool.values_list('id', flat=True))
            chosen = list(BankQuestion.objects.filter(pk__in=random.sample(ids, min(count, len(ids)))))
        if not chosen:
            return Response({'error': 'There are no past questions for that choice.'},
                            status=status.HTTP_400_BAD_REQUEST)
        section = str(request.data.get('section') or '').strip()[:60]
        if exam.format == 'jamb' and not section:
            section = str(request.data.get('subject'))[:60]
        have = set(Question.objects.filter(exam=exam).values_list('body', flat=True))
        order = Question.objects.filter(exam=exam).count()
        added = 0
        with transaction.atomic():
            for b in chosen:
                body = f'{b.passage}\n\n{b.text}' if b.passage else b.text
                if body in have:
                    continue                 # already in this exam
                letters = sorted(b.options)
                order += 1
                Question.objects.create(
                    school=exam.school, exam=exam, body=body, image_url=figure_url(b.figure) or None, question_type='mcq',
                    options=[b.options[k] for k in letters], correct_answer=b.options[b.answer],
                    topic=b.topic, mark=1, order=order, explanation=b.explanation, section=section)
                have.add(body)
                added += 1
        return Response({'added': added, 'skipped': len(chosen) - added})

    @action(detail=True, methods=['post'])
    def close(self, request, pk=None):
        """Close the exam now and submit every attempt that is still running."""
        exam = self.get_object()
        _check_can_manage(request.user, exam)
        submitted = cbt.close_exam(exam)
        return Response({'status': exam.status, 'attempts_submitted': submitted})

    @action(detail=True, methods=['post'])
    def release(self, request, pk=None):
        """Let students see their scores, and write the grades."""
        exam = self.get_object()
        _check_can_manage(request.user, exam)
        if ExamSession.objects.filter(exam=exam, status='active').exists():
            cbt.close_overdue_sessions(exam=exam)
        posted = cbt.release_results(exam)
        return Response({'results_released': True, 'grades_posted': posted})

    # -- upload / template --
    @action(detail=True, methods=['post'],
            parser_classes=[MultiPartParser, FormParser])
    def upload_questions(self, request, pk=None):
        exam = self.get_object()
        _check_can_manage(request.user, exam)
        _ensure_no_attempts(exam)
        questions_file = request.FILES.get('questions_file')
        if not questions_file:
            return Response(
                {'error': 'No file provided. Use field name "questions_file".'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not questions_file.name.lower().endswith('.docx'):
            return Response(
                {'error': f'Invalid file type. Expected a .docx file, got "{questions_file.name}".'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ctype = questions_file.content_type or ''
        allowed_ctypes = (
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'application/octet-stream',
        )
        if ctype and ctype not in allowed_ctypes:
            return Response(
                {'error': f'Invalid content type "{ctype}". Expected application/vnd.openxmlformats-officedocument.wordprocessingml.document.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = parse_question_docx(questions_file)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        replace = request.query_params.get('replace', '').lower() == 'true'
        warnings = list(result.get('warnings') or [])
        errors = []

        if replace:
            exam.question_set.all().delete()

        created = 0
        for idx, qdata in enumerate(result['questions'], 1):
            if not qdata.get('topic'):
                warnings.append(f'Question {idx} had no TOPIC set, defaulted to null')
            try:
                Question.objects.create(
                    school=request.user.school,
                    exam=exam,
                    body=qdata['body'],
                    question_type=qdata['question_type'],
                    options=qdata.get('options'),
                    correct_answer=qdata.get('correct_answer', ''),
                    accepted_answers=qdata.get('accepted_answers'),
                    topic=qdata.get('topic'),
                    difficulty=qdata.get('difficulty', 'medium'),
                    mark=qdata.get('mark', 1),
                )
                created += 1
            except Exception as e:
                errors.append(f'Question {idx}: {str(e)}')

        applied = _apply_document_metadata(
            exam, result.get('metadata') or {}, request.user.school,
        )
        return Response({
            'created': created,
            'replaced': replace,
            'errors': errors,
            'warnings': warnings,
            'applied': applied,
            'answer_key_found': result.get('answer_key_found', False),
        })

    @action(detail=False, methods=['get'])
    def question_template(self, request):
        paragraphs = [
            ('Clarriva CBT Exam Template', True),
            ('', False),
            ('EXAM: Mid-Term Examination', False),
            ('SUBJECT: Mathematics', False),
            ('CLASS: SS1', False),
            ('DURATION: 60', False),
            ('PASS_MARK: 40', False),
            ('INSTRUCTIONS: Answer all questions. Each question carries the mark indicated.', False),
            ('', False),
            ('---', False),
            ('', False),
            ('Q1. What is the capital of Nigeria?', False),
            ('A. Lagos', False),
            ('B. Abuja', False),
            ('C. Port Harcourt', False),
            ('D. Kano', False),
            ('ANSWER: B', False),
            ('DIFFICULTY: easy', False),
            ('MARK: 2', False),
            ('TOPIC: Geography', False),
            ('', False),
            ('---', False),
            ('', False),
            ('Q2. The earth revolves around the sun.', False),
            ('ANSWER: True', False),
            ('DIFFICULTY: easy', False),
            ('MARK: 1', False),
            ('TOPIC: Science', False),
            ('', False),
            ('---', False),
            ('', False),
            ('Q3. Name the largest planet in our solar system.', False),
            ('ANSWER: Jupiter', False),
            ('ACCEPT: The planet Jupiter | Jupiter planet', False),
            ('DIFFICULTY: medium', False),
            ('MARK: 2', False),
            ('TOPIC: Astronomy', False),
            ('', False),
            ('---', False),
            ('', False),
            ('TIPS & RULES', True),
            ('', False),
            ('1. The header block (EXAM, SUBJECT, CLASS, DURATION, PASS_MARK, INSTRUCTIONS) is optional.', False),
            ('2. Separate questions using --- (three dashes) on their own line.', False),
            ('3. Each question must start with Q1., Q2., Q3., etc.', False),
            ('4. For MCQ: list options as A., B., C., D. and set ANSWER: to the letter (A/B/C/D). It is resolved to the option text automatically.', False),
            ('5. For True/False: set ANSWER: True or ANSWER: False.', False),
            ('6. For Short Answer: any ANSWER: value that is not True/False.', False),
            ('7. Short answer only: ACCEPT: lists other answers that are also right, separated by |.', False),
            ('8. Numbers match as numbers, so 1540 and 1,540 are the same answer.', False),
            ('9. DIFFICULTY: easy, medium, or hard (defaults to medium).', False),
            ('10. MARK: any positive integer (defaults to 1).', False),
            ('11. TOPIC: optional category label.', False),
            ('12. Save your file as .docx and upload it.', False),
        ]
        docx_bytes = _make_docx_bytes(paragraphs)
        return FileResponse(
            io.BytesIO(docx_bytes),
            as_attachment=True,
            filename='cbt_question_template.docx',
            content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        )


class QuestionSerializer(serializers.ModelSerializer):
    # A web address, or a past-question figure served by the web app (/practice/...).
    image_url = serializers.CharField(max_length=200, required=False, allow_null=True, allow_blank=True)

    class Meta:
        model = Question
        fields = '__all__'
        read_only_fields = ('school',)

    def validate_image_url(self, value):
        if value and not (value.startswith(('https://', 'http://')) or value.startswith('/practice/')):
            raise serializers.ValidationError('Give a full web address for the picture.')
        return value or None

    def validate(self, attrs):
        qtype = attrs.get('question_type', getattr(self.instance, 'question_type', None))
        options = attrs.get('options', getattr(self.instance, 'options', None))
        if qtype == 'mcq' and (not options or len([o for o in options if str(o).strip()]) < 2):
            raise serializers.ValidationError({'options': 'A multiple choice question needs at least two options.'})
        accepted = attrs.get('accepted_answers')
        if accepted is not None and not (isinstance(accepted, list) and all(isinstance(a, str) for a in accepted)):
            raise serializers.ValidationError({'accepted_answers': 'Give a list of answers.'})
        return attrs


class QuestionViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Question.objects.all().order_by('order', 'created_at')
    serializer_class = QuestionSerializer

    def get_permissions(self):
        if self.action in {'create', 'update', 'partial_update', 'destroy'}:
            return [IsStaffOrReadOnly()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role not in STAFF_WRITE_ROLES:
            return qs.none()  # answer keys reach only the people who can manage an exam
        if user.role == 'teacher':
            from apps.teaching import subjects_taught_by
            qs = qs.filter(exam__subject_id__in=subjects_taught_by(user).values('pk'))
        exam_id = self.request.query_params.get('exam')
        if exam_id:
            qs = qs.filter(exam_id=exam_id)
        return qs

    def perform_create(self, serializer):
        exam = serializer.validated_data.get('exam')
        if exam is None:
            raise ValidationError({'exam': 'Choose the exam this question belongs to.'})
        _check_can_manage(self.request.user, exam)
        _ensure_no_attempts(exam)
        return super().perform_create(serializer)

    def perform_update(self, serializer):
        user = self.request.user
        _check_can_manage(user, serializer.instance.exam)
        new_exam = serializer.validated_data.get('exam')
        if new_exam is not None and new_exam.pk != serializer.instance.exam_id:
            _check_can_manage(user, new_exam)
            _ensure_no_attempts(new_exam)
        return super().perform_update(serializer)

    def perform_destroy(self, instance):
        _check_can_manage(self.request.user, instance.exam)
        _ensure_no_attempts(instance.exam)
        return super().perform_destroy(instance)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        return Response(self.get_serializer(instance).data)

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        return Response(self.get_serializer(qs, many=True).data)


HUB_RETAKE = ('This attempt was sat on the exam hub. It cannot be removed for a retake here: the hub has '
              'already handed it in and would not send it again.')


def is_hub_attempt(session) -> bool:
    """Sat on a school's exam hub and received by Clarriva (apps/hub/results.py marks these)."""
    return (session.device_info or {}).get('via') == 'hub'


class ExamSessionSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    result_visible = serializers.SerializerMethodField()
    from_hub = serializers.SerializerMethodField()

    class Meta:
        model = ExamSession
        fields = '__all__'
        read_only_fields = ('school', 'score', 'total_marks', 'passed', 'started_at', 'late_submission',
                            'deadline', 'last_saved_at', 'auto_submitted')

    def get_student_name(self, obj):
        return obj.student.get_full_name() if obj.student else None

    def get_result_visible(self, obj):
        return cbt.results_visible(obj.exam)

    def get_from_hub(self, obj):
        return is_hub_attempt(obj)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        user = self.context['request'].user
        if user.role == 'student':
            data.pop('session_code', None)
            if not cbt.results_visible(instance.exam):
                for key in ('score', 'total_marks', 'passed'):
                    data[key] = None
        return data


class ExamSessionViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = ExamSession.objects.select_related('student', 'exam').all()
    serializer_class = ExamSessionSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)
    http_method_names = ['get', 'post', 'delete', 'head', 'options']   # no editing of scores or answers

    def perform_destroy(self, instance):
        if is_hub_attempt(instance):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': HUB_RETAKE, 'code': 'hub_attempt'})
        super().perform_destroy(instance)

    def get_permissions(self):
        # Students save and submit their own attempt; every other write is staff only.
        if self.action in ('submit', 'save'):
            return [permissions.IsAuthenticated()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role == 'student':
            return qs.filter(student=user)
        if user.role == 'parent':
            return qs.none()
        if user.role == 'teacher':
            from apps.teaching import subjects_taught_by
            qs = qs.filter(exam__subject_id__in=subjects_taught_by(user).values('pk'))
        exam_id = self.request.query_params.get('exam_id') or self.request.query_params.get('exam')
        if exam_id:
            # Opening the results of an exam also closes attempts that ran out of time.
            cbt.close_overdue_sessions(exam_id=exam_id, school=user.school)
            qs = qs.filter(exam_id=exam_id)
        return qs

    def create(self, request, *args, **kwargs):
        return Response(
            {'error': 'Sessions cannot be created directly. Use the start endpoint.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    def _own_session(self, request):
        session = self.get_object()
        if request.user.role != 'student' or session.student != request.user:
            raise PermissionDenied('This session does not belong to you.')
        return session

    @action(detail=True, methods=['post'])
    def save(self, request, pk=None):
        """Save answers as the student types. Also tells the browser how much time is left."""
        session = self._own_session(request)
        if session.status != 'active':
            return Response({'closed': True, **_result_payload(session)})
        if cbt.is_expired(session):
            session, _ = cbt.finalize_session(session.pk, reason='time')
            return Response({'closed': True, **_result_payload(session)})
        if cbt.is_overdue(session):
            # Time is up, but the device may have been offline. Do not take more autosaves;
            # tell it to hand in its answers with Submit.
            return Response({'closed': False, 'expired': True, 'saved': 0, 'time_remaining': 0})

        answers = request.data.get('answers') or {}
        if not isinstance(answers, dict):
            return Response({'error': 'answers must be an object of question id to answer.'},
                            status=status.HTTP_400_BAD_REQUEST)
        valid = {str(i) for i in Question.objects.filter(exam=session.exam).values_list('id', flat=True)}
        saved = 0
        with transaction.atomic():
            for qid, text in answers.items():
                if str(qid) in valid:
                    ExamAnswer.objects.update_or_create(
                        session=session, question_id=qid, defaults={'answer': str(text)[:5000]})
                    saved += 1
            session.last_saved_at = timezone.now()
            session.save(update_fields=['last_saved_at'])
        return Response({'closed': False, 'saved': saved, 'time_remaining': cbt.seconds_left(session)})

    @action(detail=True, methods=['post'])
    def submit(self, request, pk=None):
        session = self._own_session(request)
        if session.status != 'active':
            return Response(_result_payload(session))      # sending Submit twice is harmless

        if cbt.is_expired(session):
            # Too late even for an offline device: the answers already saved are what count.
            session, _ = cbt.finalize_session(session.pk, reason='time')
            return Response(_result_payload(session))

        session.tab_switches = int(request.data.get('tab_switches', 0) or 0)
        session.save(update_fields=['tab_switches'])
        session, _ = cbt.finalize_session(
            session.pk, answers=request.data.get('answers'), reason='student',
            finished_in_time=request.data.get('finished_in_time') is True)
        return Response(_result_payload(session))

    @action(detail=True, methods=['get'])
    def review(self, request, pk=None):
        """A student goes through their own finished attempt: their answer, the right answer and why.
        Only for an exam set to show explanations, and only once its results are visible."""
        from .marking import correct_option_text, is_correct

        session = self._own_session(request)
        exam = session.exam
        if session.status != 'submitted' or not exam.show_explanations or not cbt.results_visible(exam):
            return Response({'error': 'Answers for this exam are not shown.'}, status=status.HTTP_403_FORBIDDEN)
        answers = session.answers or {}
        questions = []
        for q in Question.objects.filter(exam=exam).order_by('order', 'created_at'):
            given = answers.get(str(q.id))
            questions.append({
                'id': str(q.id), 'body': q.body, 'options': q.options, 'image_url': q.image_url,
                'section': q.section, 'your_answer': given, 'correct': is_correct(q, given),
                'answer': correct_option_text(q), 'explanation': q.explanation,
            })
        return Response({'exam': exam.title, 'questions': questions})

    @action(detail=True, methods=['post'])
    def reset(self, request, pk=None):
        """Staff: remove one student's attempt so they can sit the exam again. It is logged."""
        session = self.get_object()
        _check_can_manage(request.user, session.exam)
        if is_hub_attempt(session):
            return Response({'detail': HUB_RETAKE, 'code': 'hub_attempt'}, status=status.HTTP_409_CONFLICT)
        session.delete()
        return Response({'reset': True})
