from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, ValidationError

from .access import may_change_grade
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
            from apps.exams.models import Subject
            try:
                teacher_subjects = set(Subject.objects.filter(teacher=user).values_list('id', flat=True))
                form_class_ygs = user.class_set.exclude(year_group=None).values_list('year_group', flat=True)
                for yg in form_class_ygs:
                    teacher_subjects.update(
                        Subject.objects.filter(year_group=yg).values_list('id', flat=True)
                    )
                qs = qs.filter(subject_id__in=teacher_subjects)
            except AttributeError:
                pass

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
