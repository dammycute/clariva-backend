from django.db import models
from django.conf import settings
from apps.base.models import BaseUUIDModel

AUDIENCES = ('All', 'Teachers Only', 'Students Only', 'Parents Only')
# Which announcements each role may read. A blank audience on an older row means everyone.
AUDIENCE_FOR_ROLE = {
    'teacher': ('All', 'Teachers Only'),
    'student': ('All', 'Students Only'),
    'parent': ('All', 'Parents Only'),
}
MANAGE_ROLES = ('super_admin', 'school_admin', 'admin_officer', 'principal')
STAFF_READERS = ('school_admin', 'admin_officer', 'principal', 'bursary', 'teacher')


def audiences_for(role):
    """The audiences whose announcements this role reads. Staff of every kind get the staff ones."""
    if role in STAFF_READERS:
        return ('All', 'Teachers Only')
    return AUDIENCE_FOR_ROLE.get(role, ('All',))

class Announcement(BaseUUIDModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    title = models.CharField(max_length=255)
    body = models.TextField()
    audience = models.CharField(max_length=100, null=True, blank=True)
    created_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


class AnnouncementRead(BaseUUIDModel):
    """One person has opened one announcement. It is what makes the unread marks."""
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE, related_name='reads')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='announcement_reads')
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['announcement', 'user'], name='one_read_per_person')]


class Notification(BaseUUIDModel):
    NOTIF_TYPES = [
        ('attendance', 'Attendance'),
        ('exam', 'Exam'),
        ('fee', 'Fee'),
        ('announcement', 'Announcement'),
        ('grade', 'Grade'),
        ('system', 'System'),
    ]

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    notif_type = models.CharField(max_length=20, choices=NOTIF_TYPES)
    title = models.CharField(max_length=255)
    message = models.TextField()
    read = models.BooleanField(default=False)
    link = models.CharField(max_length=500, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'[{self.notif_type}] {self.title}'


class PushSubscription(BaseUUIDModel):
    """One device a person turned alerts on for. The address and keys are secrets: never shown, never in backups."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='push_subscriptions')
    endpoint = models.TextField(unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Push for {self.user_id}'
