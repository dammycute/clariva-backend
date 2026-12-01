import uuid

from django.db import transaction
from django.utils.dateparse import parse_date
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from .models import Attendance
from .rules import check_may_mark
from .serializers import AttendanceSerializer
from apps.mixins import SchoolFilterMixin
from apps.permissions import STAFF_WRITE_ROLES

STATUSES = tuple(key for key, _ in Attendance._meta.get_field('status').choices)


class AttendanceViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Attendance.objects.select_related('student').all()
    serializer_class = AttendanceSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)

    def perform_create(self, serializer):
        data = serializer.validated_data
        check_may_mark(self.request.user, data.get('class_group'), data['date'])
        instance = serializer.save(school=self.request.user.school, marked_by=self.request.user)
        self._log_activity(instance, 'created')

    def perform_update(self, serializer):
        old, data = serializer.instance, serializer.validated_data
        # allowed for the record as it is, and as it would become
        check_may_mark(self.request.user, old.class_group, old.date)
        check_may_mark(self.request.user, data.get('class_group', old.class_group), data.get('date', old.date))
        instance = serializer.save(marked_by=self.request.user)
        self._log_activity(instance, 'updated')

    def perform_destroy(self, instance):
        check_may_mark(self.request.user, instance.class_group, instance.date)
        return super().perform_destroy(instance)

    @action(detail=False, methods=['post'])
    def mark_class(self, request):
        """Save a whole class for one day: new rows are added, changed rows are corrected.

        One bad row saves nothing, and sending the same list again changes nothing.
        """
        from apps.accounts.models import User
        from apps.classes.models import Class

        day = parse_date(str(request.data.get('date') or ''))
        if day is None:
            raise ValidationError({'date': 'Choose a date.'})
        try:
            class_id = uuid.UUID(str(request.data.get('class_id')))
        except ValueError:
            raise ValidationError({'class_id': 'Choose a class.'})
        school = request.user.school
        cls = Class.objects.filter(pk=class_id, school=school).first()
        if cls is None:
            raise ValidationError({'class_id': 'Choose a class from your school.'})
        check_may_mark(request.user, cls, day)

        records = request.data.get('records')
        if not isinstance(records, list) or not records:
            raise ValidationError({'records': 'There is nothing to save.'})
        wanted = {}
        for row in records:
            try:
                student_id = uuid.UUID(str(row['student']))
                state = row['status']
            except (KeyError, TypeError, ValueError):
                raise ValidationError({'records': 'Each row needs a student and a status.'})
            if state not in STATUSES:
                raise ValidationError({'records': f'"{state}" is not present, absent or late.'})
            wanted[student_id] = state

        counts = {'created': 0, 'updated': 0, 'unchanged': 0}
        with transaction.atomic():
            # one class is saved by one request at a time
            Class.objects.select_for_update().get(pk=cls.pk)
            existing = {}
            for row in (Attendance.objects.filter(school=school, date=day, class_group=cls,
                                                  student_id__in=wanted).order_by('marked_at')):
                existing[row.student_id] = row
            in_class = set(User.objects.filter(
                pk__in=wanted, school=school, role='student',
                student_profile__class_group=cls).values_list('pk', flat=True))
            if set(wanted) - in_class - set(existing):
                raise ValidationError({'records': 'Some of those students are not in this class. Nothing was saved.'})
            for student_id, state in wanted.items():
                row = existing.get(student_id)
                if row is None:
                    Attendance.objects.create(school=school, student_id=student_id, class_group=cls,
                                              date=day, status=state, marked_by=request.user)
                    counts['created'] += 1
                elif row.status != state:
                    row.status, row.marked_by = state, request.user
                    row.save(update_fields=['status', 'marked_by'])
                    counts['updated'] += 1
                else:
                    counts['unchanged'] += 1
        return Response(counts)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if user.role == 'student':
            return qs.filter(student=user)

        if user.role == 'teacher':
            # their form classes only; a teacher with none sees nothing, not everybody
            qs = qs.filter(student__student_profile__class_group_id__in=user.class_set.values_list('id', flat=True))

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
