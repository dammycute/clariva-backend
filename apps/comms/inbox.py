"""One inbox for each person: their own notices plus the announcements meant for them, each with a read mark.

It is what the bell in the top bar shows, for every role. It lives under `/api/portal/`, the one door a parent
account has. A person only ever sees and marks their own: a notice is read for the person it was made for, and an
announcement is read per person (the same `AnnouncementRead` marks the Announcements page uses).
"""
from django.core.exceptions import ValidationError
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import AnnouncementRead, Notification
from .portal import readable

LIMIT = 20
SNIPPET = 140


def _mine(user):
    """This person's own notices. Never the school's, so marking one read cannot change anyone else's."""
    if getattr(user, 'school_id', None) is None:
        return Notification.objects.none()
    return Notification.objects.filter(school_id=user.school_id, recipient=user)


def _snippet(text):
    text = ' '.join((text or '').split())
    return text if len(text) <= SNIPPET else text[:SNIPPET - 1].rstrip() + '…'


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_inbox(request):
    user = request.user
    notices = list(_mine(user).order_by('-created_at')[:LIMIT])
    announcements = list(readable(user)[:LIMIT])
    seen = set(AnnouncementRead.objects.filter(user=user, announcement__in=announcements)
               .values_list('announcement_id', flat=True))
    items = [{
        'id': str(n.id), 'kind': 'notification', 'type': n.notif_type, 'title': n.title, 'message': n.message,
        'link': n.link or '', 'read': n.read, 'at': n.created_at.isoformat(),
    } for n in notices] + [{
        'id': str(a.id), 'kind': 'announcement', 'type': 'announcement', 'title': a.title, 'message': _snippet(a.body),
        'link': '', 'read': a.id in seen, 'at': a.published_at.isoformat(),
    } for a in announcements]
    items.sort(key=lambda i: i['at'], reverse=True)
    unread = (_mine(user).filter(read=False).count()
              + readable(user).exclude(reads__user=user).count())
    return Response({'unread': unread, 'items': items[:LIMIT]})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def portal_inbox_read(request):
    """Mark one item read: `{kind: 'notification' | 'announcement', id}`."""
    kind, pk = request.data.get('kind'), request.data.get('id')
    try:
        if kind == 'notification':
            found = _mine(request.user).filter(pk=pk).update(read=True)
        elif kind == 'announcement':
            item = readable(request.user).filter(pk=pk).first()
            found = 0
            if item is not None:
                AnnouncementRead.objects.get_or_create(announcement=item, user=request.user)
                found = 1
        else:
            return Response({'detail': 'Say which kind of item it is.'}, status=status.HTTP_400_BAD_REQUEST)
    except (ValidationError, ValueError):                  # a malformed id is simply not found
        found = 0
    if not found:
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    return Response({'read': True})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def portal_inbox_read_all(request):
    user = request.user
    changed = _mine(user).filter(read=False).update(read=True)
    mine = list(readable(user).values_list('pk', flat=True))
    have = set(AnnouncementRead.objects.filter(user=user, announcement_id__in=mine).values_list('announcement_id', flat=True))
    AnnouncementRead.objects.bulk_create([AnnouncementRead(announcement_id=pk, user=user) for pk in mine if pk not in have])
    return Response({'read': changed + len(mine) - len(have)})
