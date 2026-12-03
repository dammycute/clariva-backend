from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError

from .access import may_change_grade, may_enter_marks
from .bulk import save_class_marks
from .models import Grade, MARKS
from .serializers import GradeSerializer
from .services import GradeService
from apps.mixins import SchoolFilterMixin
from apps.permissions import STAFF_WRITE_ROLES


class GradeViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Grade.objects.select_related('student', 'subject').all()
    serializer_class = GradeSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)

    def create(self, request, *args, **kwargs):
        """A student with no mark typed yet is not a result, so no row is made for them."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not any(serializer.validated_data.get(field) is not None for field in MARKS):
            return Response(
                {'saved': False, 'detail': 'No marks were entered, so no grade was saved.'},
                status=status.HTTP_200_OK,
            )
        self.perform_create(serializer)
        return Response(serializer.data, status=status.HTTP_201_CREATED,
                        headers=self.get_success_headers(serializer.data))

    def perform_destroy(self, instance):
        # The serializer checks never run on delete, so the stored row is checked here.
        if not may_change_grade(self.request.user, instance):
            raise PermissionDenied('You do not teach this subject or class.')
        if instance.results_status == 'approved':
            raise ValidationError(
                'These marks are approved, so they cannot be deleted. '
                'Ask a principal to send them back first.'
            )
        return super().perform_destroy(instance)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if user.role == 'student':
            return qs.filter(student=user, results_status='approved')

        if user.role == 'teacher':
            from apps.teaching import marks_visible_to
            qs = qs.filter(marks_visible_to(user))

        filters = {
            'student_id': self.request.query_params.get('student_id'),
            'subject_id': self.request.query_params.get('subject'),
            'term': self.request.query_params.get('term'),
            'academic_year': self.request.query_params.get('academic_year'),
        }
        for field, value in filters.items():
            if value:
                qs = qs.filter(**{field: value})
        class_id = self.request.query_params.get('class_id')
        if class_id:
            qs = qs.filter(student__student_profile__class_group_id=class_id)
        return qs

    @action(detail=False, methods=['get'])
    def assessments(self, request):
        """Every CBT set for this class and subject this term, and which part of the grade each counts towards."""
        from django.db.models import Q
        from apps.classes.models import Class
        from apps.exams.cbt import results_visible
        from apps.exams.models import Exam, ExamSession, Subject
        from apps.students.models import StudentProfile

        q = request.query_params
        try:
            cls = Class.objects.get(pk=q.get('class_id'), school=request.user.school)
            subject = Subject.objects.get(pk=q.get('subject_id'), school=request.user.school)
        except (Class.DoesNotExist, Subject.DoesNotExist, DjangoValidationError, ValueError):
            raise PermissionDenied('That class or subject is not part of your school.')
        if not may_enter_marks(request.user, subject, class_obj=cls):
            raise PermissionDenied('You do not teach this subject or class.')
        exams = (Exam.objects.filter(school=request.user.school, subject=subject, term=q.get('term'),
                                     academic_year=q.get('academic_year'))
                 .filter(Q(classes=cls) | Q(class_group=cls)).exclude(status__in=('draft', 'archived'))
                 .distinct().order_by('created_at'))
        class_students = StudentProfile.objects.filter(school=request.user.school, class_group=cls).values_list('user_id', flat=True)
        rows = []
        for exam in exams:
            taken = ExamSession.objects.filter(exam=exam, status='submitted', student_id__in=class_students).count()
            rows.append({'id': str(exam.id), 'title': exam.title, 'component': exam.component or '',
                         'status': exam.status, 'taken': taken, 'students': len(class_students),
                         'scores_visible': results_visible(exam)})
        return Response(rows)

    @action(detail=False, methods=['post'])
    def count_assessment(self, request):
        """Choose which part of the grade a CBT counts towards (or none). The scores are reworked."""
        from apps.classes.models import Class
        from apps.exams.cbt import set_counts_towards
        from apps.exams.models import Exam
        from apps.exams.views import GRADED_COMPONENTS

        component = request.data.get('component') or ''
        if component and component not in GRADED_COMPONENTS:
            raise ValidationError({'component': 'Choose CA 1, CA 2, Assignment, Exam or none.'})
        try:
            exam = Exam.objects.select_related('subject').get(pk=request.data.get('exam_id'), school=request.user.school)
            cls = Class.objects.get(pk=request.data.get('class_id'), school=request.user.school)
        except (Exam.DoesNotExist, Class.DoesNotExist, DjangoValidationError, ValueError):
            raise PermissionDenied('That exam or class is not part of your school.')
        if exam.subject is None or not may_enter_marks(request.user, exam.subject, class_obj=cls):
            raise PermissionDenied('You do not teach this subject or class.')
        set_counts_towards(exam, component)
        return Response({'id': str(exam.id), 'component': component})

    @action(detail=False, methods=['post'])
    def save_class(self, request):
        """A whole class's marks for one subject, in one request. See ``bulk``."""
        counts, refused = save_class_marks(self, request.data)
        if refused:
            noun = 'student has' if len(refused) == 1 else 'students have'
            return Response(
                {'detail': f'Nothing was saved. {len(refused)} {noun} a problem.', 'rows': refused},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(counts)

    @action(detail=False, methods=['post'])
    def submit_class(self, request):
        class_id = request.data.get('class_id')
        term = request.data.get('term')
        academic_year = request.data.get('academic_year')
        subject_id = request.data.get('subject_id')
        try:
            result = GradeService.submit_class(request.user, class_id, subject_id, term, academic_year)
            return Response(result)
        except (PermissionDenied, ValidationError) as e:
            return Response({'error': str(e)}, status=getattr(e, 'status_code', 400))

    @action(detail=False, methods=['post'])
    def approve_class(self, request):
        class_id = request.data.get('class_id')
        term = request.data.get('term')
        academic_year = request.data.get('academic_year')
        subject_id = request.data.get('subject_id')
        try:
            result = GradeService.approve_class(request.user, class_id, subject_id, term, academic_year)
            return Response(result)
        except (PermissionDenied, ValidationError) as e:
            return Response({'error': str(e)}, status=getattr(e, 'status_code', 400))

    @action(detail=False, methods=['post'])
    def reject_class(self, request):
        class_id = request.data.get('class_id')
        term = request.data.get('term')
        academic_year = request.data.get('academic_year')
        subject_id = request.data.get('subject_id')
        note = request.data.get('note', '')
        try:
            result = GradeService.reject_class(request.user, class_id, subject_id, term, academic_year, note)
            return Response(result)
        except (PermissionDenied, ValidationError) as e:
            return Response({'error': str(e)}, status=getattr(e, 'status_code', 400))

    @action(detail=False, methods=['post'])
    def reopen_class(self, request):
        data = request.data
        try:
            result = GradeService.reopen_class(
                request.user, data.get('class_id'), data.get('subject_id'), data.get('term'),
                data.get('academic_year'), data.get('reason', ''))
            return Response(result)
        except (PermissionDenied, ValidationError) as e:
            return Response({'error': str(e)}, status=getattr(e, 'status_code', 400))
