from rest_framework import viewsets
from .models import Attendance
from .serializers import AttendanceSerializer
from apps.mixins import SchoolFilterMixin
from apps.permissions import STAFF_WRITE_ROLES


class AttendanceViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Attendance.objects.select_related('student').all()
    serializer_class = AttendanceSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)

    def perform_create(self, serializer):
        instance = serializer.save(school=self.request.user.school, marked_by=self.request.user)
        self._log_activity(instance, 'created')

    def perform_update(self, serializer):
        instance = serializer.save(marked_by=self.request.user)
        self._log_activity(instance, 'updated')

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if user.role == 'student':
            return qs.filter(student=user)

        if user.role == 'teacher':
            teacher_classes = user.class_set.values_list('id', flat=True)
            if teacher_classes:
                qs = qs.filter(student__student_profile__class_group_id__in=teacher_classes)

        class_id = self.request.query_params.get('class_id')
        date = self.request.query_params.get('date')
        student_id = self.request.query_params.get('student_id')
        if class_id:
            qs = qs.filter(student__student_profile__class_group_id=class_id)
        if date:
            qs = qs.filter(date=date)
        if student_id:
            qs = qs.filter(student_id=student_id)
        return qs
