from django.db.models import Q
from rest_framework import serializers, viewsets
from rest_framework.response import Response
from apps.mixins import SchoolFilterMixin
from .models import AUDIENCES, AUDIENCE_FOR_ROLE, MANAGE_ROLES, Announcement, Notification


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
        if user.role == 'student':
            qs = qs.filter(recipient=user)
        elif user.role == 'parent':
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
