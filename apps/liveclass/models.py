"""Live video classes for tutorial centres (TUTORIAL_CENTRES_PLAN.md, section 4).

The video itself runs on LiveKit. Clarriva keeps the timetable, decides who may join, hands out short-lived
join passes, and keeps attendance and the recording.
"""
import uuid

from django.conf import settings
from django.db import models

from apps.base.models import BaseUUIDModel


def new_room():
    return uuid.uuid4().hex


class LiveClass(BaseUUIDModel):
    SCHEDULED, LIVE, ENDED, CANCELLED = 'scheduled', 'live', 'ended', 'cancelled'
    STATUSES = ((SCHEDULED, 'Scheduled'), (LIVE, 'Live'), (ENDED, 'Ended'), (CANCELLED, 'Cancelled'))

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    batch = models.ForeignKey('classes.Class', on_delete=models.CASCADE, related_name='live_classes')
    title = models.CharField(max_length=120)
    subject = models.CharField(max_length=60, blank=True)
    tutor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='live_classes_taught')
    starts_at = models.DateTimeField()
    minutes = models.PositiveSmallIntegerField(default=60)          # planned length
    status = models.CharField(max_length=10, choices=STATUSES, default=SCHEDULED)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    # The LiveKit room. Never sent to the browser except inside a join pass.
    room = models.CharField(max_length=40, unique=True, default=new_room, editable=False)
    egress_id = models.CharField(max_length=80, blank=True)          # the LiveKit recording job
    recording_key = models.CharField(max_length=200, blank=True)     # the file in R2, once it is ready
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-starts_at',)
        indexes = [models.Index(fields=['school', 'status', 'starts_at'])]

    def __str__(self):
        return f'{self.title} ({self.starts_at:%d %b %Y %H:%M})'


class LiveClassAttendance(BaseUUIDModel):
    """One person in one class. Reconnecting adds to the same row, so `seconds` is the total time inside."""
    live_class = models.ForeignKey(LiveClass, on_delete=models.CASCADE, related_name='attendance')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='live_attendance')
    first_joined_at = models.DateTimeField(null=True, blank=True)
    last_left_at = models.DateTimeField(null=True, blank=True)
    in_room_since = models.DateTimeField(null=True, blank=True)      # set while connected
    seconds = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['live_class', 'user'], name='one_attendance_per_class')]

    def seconds_until(self, now):
        extra = (now - self.in_room_since).total_seconds() if self.in_room_since else 0
        return self.seconds + max(0, int(extra))
