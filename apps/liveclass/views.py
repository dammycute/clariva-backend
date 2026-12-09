"""Live classes API (TUTORIAL_CENTRES_PLAN.md, section 4).

Who may join: the class's tutor, the centre's admins and the students of that batch, while the class is live.
A forwarded link gives nothing: the join pass is made per person, on request, after these checks.
"""
import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.mixins import SchoolFilterMixin
from apps.permissions import ADMIN_ROLES, STAFF_WRITE_ROLES
from apps.schools.centres import is_centre

from . import livekit
from .models import LiveClass, LiveClassAttendance

log = logging.getLogger(__name__)


class CentreOnly(permissions.BasePermission):
    message = 'Live classes are for tutorial centres.'

    def has_permission(self, request, view):
        return is_centre(getattr(request.user, 'school', None))


def student_batch_id(user):
    profile = getattr(user, 'student_profile', None)
    return profile.class_group_id if profile else None


def is_admin(user):
    return user.role in ADMIN_ROLES


def runs(user, live_class):
    """May this person start, end or change the class? Its tutor and the centre's admins."""
    return is_admin(user) or (user.role == 'teacher' and live_class.tutor_id == user.pk)


def live_minutes_today(school_id, now):
    """How long the centre's classes have been live today, in minutes (the daily cap, plan section 4)."""
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    total = 0
    for c in LiveClass.objects.filter(school_id=school_id, started_at__isnull=False).exclude(
            ended_at__lt=start).exclude(started_at__gte=now):
        begin = max(c.started_at, start)
        total += ((c.ended_at or now) - begin).total_seconds()
    return int(total // 60)


def person_minutes_this_month(now):
    """Everyone's minutes in classes this month, across the platform. LiveKit's free plan bills these."""
    start = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = LiveClassAttendance.objects.filter(first_joined_at__gte=start)
    done = rows.aggregate(s=Sum('seconds'))['s'] or 0
    running = sum((now - a.in_room_since).total_seconds() for a in rows.filter(in_room_since__isnull=False))
    return int((done + running) // 60)


def over_monthly_limit(now):
    limit = settings.LIVECLASS_MONTHLY_MINUTES
    return bool(limit) and person_minutes_this_month(now) >= limit


def mark_joined(live_class, user, now):
    att, _ = LiveClassAttendance.objects.get_or_create(live_class=live_class, user=user)
    if att.first_joined_at is None:
        att.first_joined_at = now
    if att.in_room_since is None:
        att.in_room_since = now
    att.save()
    return att


def mark_left(live_class, user, now):
    att = LiveClassAttendance.objects.filter(live_class=live_class, user=user).first()
    if att and att.in_room_since:
        att.seconds = att.seconds_until(now)
        att.in_room_since = None
        att.last_left_at = now
        att.save()


def close_attendance(live_class, now):
    for att in live_class.attendance.filter(in_room_since__isnull=False):
        mark_left(live_class, att.user, now)


class LiveClassSerializer(serializers.ModelSerializer):
    batch_name = serializers.CharField(source='batch.name', read_only=True)
    tutor_name = serializers.SerializerMethodField()
    has_recording = serializers.SerializerMethodField()

    class Meta:
        model = LiveClass
        fields = ('id', 'batch', 'batch_name', 'title', 'subject', 'tutor', 'tutor_name', 'starts_at', 'minutes',
                  'status', 'started_at', 'ended_at', 'has_recording', 'created_at')
        read_only_fields = ('status', 'started_at', 'ended_at', 'created_at')

    def get_tutor_name(self, obj):
        return obj.tutor.get_full_name() if obj.tutor else ''

    def get_has_recording(self, obj):
        return bool(obj.recording_key)

    def validate_minutes(self, value):
        if not 15 <= value <= settings.LIVECLASS_DAILY_MINUTES:
            raise ValidationError(f'A class can be 15 to {settings.LIVECLASS_DAILY_MINUTES} minutes long.')
        return value

    def validate_tutor(self, value):
        if value is not None and value.role not in STAFF_WRITE_ROLES:
            raise ValidationError('Choose a tutor.')
        return value


class LiveClassViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = LiveClass.objects.select_related('batch', 'tutor').all()
    serializer_class = LiveClassSerializer
    write_roles = STAFF_WRITE_ROLES
    read_roles = STAFF_WRITE_ROLES + ('student',)

    def get_permissions(self):
        if self.action in ('join', 'leave'):       # students join and leave; everything else they only read
            return [permissions.IsAuthenticated(), CentreOnly()]
        return [*super().get_permissions(), CentreOnly()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.role == 'student':
            qs = qs.filter(batch_id=student_batch_id(user)).exclude(status=LiveClass.CANCELLED)
        when = self.request.query_params.get('when')
        if when == 'upcoming':
            qs = qs.filter(status__in=(LiveClass.SCHEDULED, LiveClass.LIVE)).order_by('starts_at')
        elif when == 'past':
            qs = qs.filter(status__in=(LiveClass.ENDED, LiveClass.CANCELLED))
        return qs

    def perform_create(self, serializer):
        user = self.request.user
        tutor = serializer.validated_data.get('tutor')
        if user.role == 'teacher' and tutor not in (None, user):
            raise PermissionDenied('Tutors schedule their own classes.')
        serializer.save(school_id=user.school_id, tutor=tutor or (user if user.role == 'teacher' else None))

    def perform_update(self, serializer):
        if not runs(self.request.user, serializer.instance):
            raise PermissionDenied('Only the tutor or a centre admin can change this class.')
        if serializer.instance.status != LiveClass.SCHEDULED:
            raise ValidationError({'error': 'Only a class that has not started can be changed.'})
        if self.request.user.role == 'teacher' and serializer.validated_data.get('tutor', self.request.user) != self.request.user:
            raise PermissionDenied('Tutors schedule their own classes.')
        serializer.save()

    def perform_destroy(self, instance):
        if not runs(self.request.user, instance):
            raise PermissionDenied('Only the tutor or a centre admin can remove this class.')
        if instance.status == LiveClass.LIVE:
            raise ValidationError({'error': 'End the class first.'})
        instance.delete()

    # -- running a class --

    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        live_class = self.get_object()
        if not runs(request.user, live_class):
            raise PermissionDenied('Only the tutor or a centre admin can start this class.')
        if live_class.status != LiveClass.SCHEDULED:
            return Response({'error': 'This class has already started or ended.'}, status=status.HTTP_400_BAD_REQUEST)
        if not livekit.configured():
            return Response({'error': 'Live classes are not set up yet. Ask the Clarriva team.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        now = timezone.now()
        used = live_minutes_today(live_class.school_id, now)
        if used >= settings.LIVECLASS_DAILY_MINUTES:
            return Response({'error': f'Your centre has used today\'s {settings.LIVECLASS_DAILY_MINUTES} minutes '
                                      'of live class. Try again tomorrow.'}, status=status.HTTP_400_BAD_REQUEST)
        if over_monthly_limit(now):
            log.warning('Live class minutes for the month are used up; class %s not started', live_class.pk)
            return Response({'error': 'Live classes are paused for this month. Ask the Clarriva team.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)
        live_class.status, live_class.started_at = LiveClass.LIVE, now
        live_class.save(update_fields=['status', 'started_at'])
        if livekit.recording_ready():
            try:
                live_class.egress_id = livekit.start_recording(live_class.room)
                live_class.save(update_fields=['egress_id'])
            except Exception:                        # the class goes ahead without a recording
                log.exception('Could not start the recording of live class %s', live_class.pk)
        return Response({**self.get_serializer(live_class).data, 'minutes_left_today':
                         settings.LIVECLASS_DAILY_MINUTES - used})

    @action(detail=True, methods=['post'])
    def end(self, request, pk=None):
        live_class = self.get_object()
        if not runs(request.user, live_class):
            raise PermissionDenied('Only the tutor or a centre admin can end this class.')
        if live_class.status == LiveClass.SCHEDULED:
            live_class.status = LiveClass.CANCELLED
            live_class.save(update_fields=['status'])
            return Response(self.get_serializer(live_class).data)
        if live_class.status != LiveClass.LIVE:
            return Response(self.get_serializer(live_class).data)
        finish(live_class, timezone.now())
        return Response(self.get_serializer(live_class).data)

    @action(detail=True, methods=['post'])
    def join(self, request, pk=None):
        live_class = get_object_or_404(LiveClass, pk=pk, school_id=request.user.school_id)
        user = request.user
        tutor = user.role in STAFF_WRITE_ROLES
        if user.role == 'student':
            if student_batch_id(user) != live_class.batch_id:
                raise PermissionDenied('This class is for another batch.')
        elif not tutor:
            raise PermissionDenied('You cannot join this class.')
        if live_class.status != LiveClass.LIVE:
            message = ('The class has not started yet.' if live_class.status == LiveClass.SCHEDULED
                       else 'This class has ended.')
            return Response({'error': message}, status=status.HTTP_400_BAD_REQUEST)
        if not livekit.configured():
            return Response({'error': 'Live classes are not set up yet.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if user.role == 'student':
            with transaction.atomic():
                seen = (live_class.attendance.select_for_update().filter(user__role='student',
                                                                         first_joined_at__isnull=False)
                        .exclude(user=user).count())
                if seen >= settings.LIVECLASS_MAX_STUDENTS:
                    return Response({'error': f'This class is full ({settings.LIVECLASS_MAX_STUDENTS} students).'},
                                    status=status.HTTP_400_BAD_REQUEST)
                mark_joined(live_class, user, timezone.now())
        else:
            mark_joined(live_class, user, timezone.now())
        name = user.get_full_name() or user.username
        return Response({'url': settings.LIVEKIT_URL, 'tutor': tutor,
                         'token': livekit.join_pass(live_class.room, str(user.pk), name, tutor),
                         'title': live_class.title})

    @action(detail=True, methods=['post'])
    def leave(self, request, pk=None):
        live_class = get_object_or_404(LiveClass, pk=pk, school_id=request.user.school_id)
        mark_left(live_class, request.user, timezone.now())
        return Response({'ok': True})

    @action(detail=True, methods=['get'])
    def attendance(self, request, pk=None):
        live_class = self.get_object()
        if request.user.role not in STAFF_WRITE_ROLES:
            raise PermissionDenied('Only staff can see attendance.')
        from apps.accounts.models import User
        now = timezone.now()
        rows = {a.user_id: a for a in live_class.attendance.select_related('user')}
        students = User.objects.filter(school_id=live_class.school_id, role='student', is_active=True,
                                       student_profile__class_group_id=live_class.batch_id).order_by('first_name', 'last_name')
        out = []
        for s in students:
            a = rows.get(s.pk)
            out.append({'id': str(s.pk), 'name': s.get_full_name() or s.username, 'present': bool(a and a.first_joined_at),
                        'minutes': round(a.seconds_until(now) / 60) if a else 0,
                        'joined_at': a.first_joined_at if a else None, 'in_class': bool(a and a.in_room_since)})
        return Response({'class': self.get_serializer(live_class).data, 'students': out,
                         'present': sum(r['present'] for r in out)})

    @action(detail=True, methods=['get'])
    def recording(self, request, pk=None):
        live_class = self.get_object()                 # students only reach their own batch's classes
        if not live_class.recording_key:
            return Response({'error': 'There is no recording of this class yet.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'url': livekit.recording_link(live_class.recording_key)})


def finish(live_class, now):
    live_class.status, live_class.ended_at = LiveClass.ENDED, now
    live_class.save(update_fields=['status', 'ended_at'])
    close_attendance(live_class, now)
    if live_class.egress_id and livekit.configured():
        try:
            livekit.stop_recording(live_class.egress_id)
        except Exception:
            log.exception('Could not stop the recording of live class %s', live_class.pk)


class WebhookView(APIView):
    """LiveKit tells us who joined and left, when a room closes and when a recording is saved.
    Signed with our API secret; anything unsigned is ignored."""
    authentication_classes = ()
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = 'livekit_webhook'

    def post(self, request):
        event = livekit.read_webhook(request.body, request.headers.get('Authorization', ''))
        if event is None:
            return Response({'error': 'Bad signature.'}, status=status.HTTP_401_UNAUTHORIZED)
        kind = event.get('event')
        room = (event.get('room') or {}).get('name') or (event.get('egressInfo') or {}).get('roomName')
        live_class = LiveClass.objects.filter(room=room).first() if room else None
        if live_class is None:
            return Response({'ok': True})
        now = timezone.now()
        identity = (event.get('participant') or {}).get('identity')
        if kind in ('participant_joined', 'participant_left') and identity:
            from apps.accounts.models import User
            user = User.objects.filter(pk=identity, school_id=live_class.school_id).first()
            if user:
                (mark_joined if kind == 'participant_joined' else mark_left)(live_class, user, now)
        elif kind == 'room_finished' and live_class.status == LiveClass.LIVE:
            finish(live_class, now)
        elif kind == 'egress_ended':
            info = event.get('egressInfo') or {}
            files = info.get('fileResults') or ([info['file']] if info.get('file') else [])
            if files and (info.get('status') in (None, 'EGRESS_COMPLETE')):
                live_class.recording_key = livekit.recording_key(live_class.room)
                live_class.save(update_fields=['recording_key'])
        return Response({'ok': True})
