"""What a signed-in person reads: the announcements meant for them, with unread marks (plan S16).

Every role reads here, parents included (`/api/portal/` is the one door a parent account has). Only
published announcements of the person's own school, for the audiences their role belongs to.
"""
from django.db.models import Q
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import Announcement, AnnouncementRead, audiences_for


def readable(user):
    """The announcements this person may read, newest first."""
    if getattr(user, 'school_id', None) is None:
        return Announcement.objects.none()
    allowed = audiences_for(user.role)
    return (Announcement.objects.filter(school_id=user.school_id, published_at__isnull=False)
            .filter(Q(audience__in=allowed) | Q(audience__isnull=True) | Q(audience=''))
            .select_related('created_by').order_by('-published_at'))


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_announcements(request):
    items = list(readable(request.user)[:100])
    seen = set(AnnouncementRead.objects.filter(user=request.user, announcement__in=items).values_list('announcement_id', flat=True))
    rows = [{
        'id': str(a.id), 'title': a.title, 'body': a.body, 'published_at': a.published_at.isoformat(),
        'by': (a.created_by.get_full_name() or '') if a.created_by else '', 'read': a.id in seen,
    } for a in items]
    return Response({'unread': sum(1 for r in rows if not r['read']), 'items': rows})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def portal_announcement_read(request, pk):
    try:
        item = readable(request.user).filter(pk=pk).first()
    except Exception:                                   # a malformed id is simply not found
        item = None
    if item is None:
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    AnnouncementRead.objects.get_or_create(announcement=item, user=request.user)
    return Response({'read': True})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def portal_announcements_read_all(request):
    mine = list(readable(request.user).values_list('pk', flat=True))
    have = set(AnnouncementRead.objects.filter(user=request.user, announcement_id__in=mine).values_list('announcement_id', flat=True))
    AnnouncementRead.objects.bulk_create([AnnouncementRead(announcement_id=pk, user=request.user) for pk in mine if pk not in have])
    return Response({'read': len(mine) - len(have)})
