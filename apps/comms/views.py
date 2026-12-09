from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from apps.mixins import SchoolFilterMixin
from apps.messaging import events
from .models import AUDIENCES, AUDIENCE_FOR_ROLE, MANAGE_ROLES, Announcement, Notification, audiences_for
from .push import push_to


class AnnouncementSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = '__all__'
        read_only_fields = ('school', 'created_by')

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.get_full_name() or obj.created_by.email
        return None

    def validate_audience(self, value):
        if value in (None, ''):
            return 'All'
        if value not in AUDIENCES:
            raise serializers.ValidationError(
                'Choose All, Teachers Only, Students Only or Parents Only.'
            )
        return value

    def validate(self, attrs):
        # Only a new announcement defaults to everyone; editing the title must not widen it.
        if self.instance is None and attrs.get('audience') in (None, ''):
            attrs['audience'] = 'All'
        return attrs


class AnnouncementViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Announcement.objects.all()
    serializer_class = AnnouncementSerializer
    # Teachers used to be able to edit announcements; only the admin roles may now.
    write_roles = MANAGE_ROLES

    def get_queryset(self):
        qs = super().get_queryset()
        if getattr(self.request.user, 'role', None) in MANAGE_ROLES:
            return qs
        allowed = AUDIENCE_FOR_ROLE.get(getattr(self.request.user, 'role', None), ('All',))
        return qs.filter(published_at__isnull=False).filter(
            Q(audience__in=allowed) | Q(audience__isnull=True) | Q(audience='')
        )

    def perform_create(self, serializer):
        # `school` is read-only on the serializer, so it must be set here or the insert fails.
        instance = serializer.save(school=self.request.user.school, created_by=self.request.user)
        self._log_activity(instance, 'created')
        if instance.published_at:
            self._tell_families(instance)

    def perform_update(self, serializer):
        was_published = bool(serializer.instance.published_at)
        instance = serializer.save()
        self._log_activity(instance, 'updated')
        if instance.published_at and not was_published:
            self._tell_families(instance)

    def _tell_families(self, announcement):
        """Email the families it is for, once, when it is published. Off unless the school switched school
        mail on, and a mail problem never undoes the publishing."""
        self._push(announcement)
        if announcement.audience in ('Teachers Only',):
            return
        from apps.students.models import StudentProfile
        students = [p.user for p in StudentProfile.objects.filter(school=announcement.school, student_status='active').select_related('user')]
        events.safely(events.announcement, announcement.school, announcement.title, announcement.body, students)

    def _push(self, announcement):
        """A phone alert for everyone the announcement is for."""
        from django.contrib.auth import get_user_model
        # Where each role reads announcements (the same pages as newsPath in web/src/lib/inbox.ts).
        pages = {'student': '/student/news', 'teacher': '/teacher/news', 'parent': '/guardian/news', 'bursary': '/bursary/news',
                 'principal': '/principal/comms', 'school_admin': '/dashboard/comms', 'admin_officer': '/dashboard/comms'}
        for role, page in pages.items():
            if announcement.audience in (None, '', 'All') or announcement.audience in audiences_for(role):
                ids = get_user_model().objects.filter(school=announcement.school, role=role, is_active=True).values_list('id', flat=True)
                push_to(list(ids), announcement.title, announcement.body, f'{page}?open={announcement.id}')

    @action(detail=True, methods=['post'])
    def publish(self, request, pk=None):
        item = self.get_object()
        if not item.published_at:
            item.published_at = timezone.now()
            item.save(update_fields=['published_at'])
            self._log_activity(item, 'published')
            self._tell_families(item)
        return Response(self.get_serializer(item).data)

    @action(detail=True, methods=['post'])
    def unpublish(self, request, pk=None):
        item = self.get_object()
        if item.published_at:
            item.published_at = None
            item.save(update_fields=['published_at'])
            self._log_activity(item, 'unpublished')
        return Response(self.get_serializer(item).data)


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = '__all__'
        read_only_fields = ('school',)


class NotificationViewSet(SchoolFilterMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Notification.objects.all()
    serializer_class = NotificationSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role not in MANAGE_ROLES:
            qs = qs.filter(recipient=user)
        return qs

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)
