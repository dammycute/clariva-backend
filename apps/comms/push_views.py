"""A person turns alerts on or off for the device they are using. Lives under /api/portal/, open to every role."""
from django.conf import settings
from rest_framework import permissions, serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import PushSubscription
from .push import enabled


class SubscribeSerializer(serializers.Serializer):
    endpoint = serializers.URLField(max_length=2000)
    p256dh = serializers.CharField(max_length=255)
    auth = serializers.CharField(max_length=255)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def push_key(request):
    """The public key the browser needs to subscribe. Empty when push is switched off."""
    return Response({'enabled': enabled(), 'key': settings.VAPID_PUBLIC_KEY if enabled() else ''})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def push_subscribe(request):
    if not enabled():
        return Response({'detail': 'Alerts are not switched on.'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    data = SubscribeSerializer(data=request.data)
    data.is_valid(raise_exception=True)
    v = data.validated_data
    # One device, one owner: signing in as someone else on the same browser moves the subscription to them.
    PushSubscription.objects.update_or_create(
        endpoint=v['endpoint'],
        defaults={'user': request.user, 'p256dh': v['p256dh'], 'auth': v['auth'],
                  'user_agent': request.META.get('HTTP_USER_AGENT', '')[:300]},
    )
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def push_unsubscribe(request):
    endpoint = request.data.get('endpoint') if hasattr(request.data, 'get') else None
    if endpoint:
        PushSubscription.objects.filter(user=request.user, endpoint=endpoint).delete()
    return Response(status=status.HTTP_204_NO_CONTENT)
