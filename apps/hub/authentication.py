"""Cloud side: who sent this request? A paired hub, proved by its signature (see signing.py).

The request's user stays anonymous and the hub is `request.auth`, so nothing a hub does is ever taken for a
person's action (the audit log, role checks and the billing gate all look at the user).
"""
import time
import uuid

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from .models import Hub
from .signing import H_ID, H_NONCE, H_SIG, H_TIME, MAX_SKEW_SECONDS, signature_ok

REFUSED = 'This hub is not recognised. Pair it again from the school dashboard.'


def _header(request, name):
    return request.META.get('HTTP_' + name.upper().replace('-', '_'), '')


class HubSignatureAuthentication(BaseAuthentication):

    def authenticate(self, request):
        hub_id = _header(request, H_ID)
        if not hub_id:
            return None
        timestamp, nonce, signature = _header(request, H_TIME), _header(request, H_NONCE), _header(request, H_SIG)
        if not (timestamp.isdigit() and abs(time.time() - int(timestamp)) <= MAX_SKEW_SECONDS):
            raise AuthenticationFailed('The hub clock is wrong. Set the laptop date and time, then try again.')
        if not (8 <= len(nonce) <= 64 and signature):
            raise AuthenticationFailed(REFUSED)
        try:
            hub = Hub.objects.select_related('school').get(pk=uuid.UUID(hub_id))
        except (ValueError, Hub.DoesNotExist):
            raise AuthenticationFailed(REFUSED)
        if hub.status != Hub.PAIRED:
            raise AuthenticationFailed(REFUSED)

        body = request._request.body if request.method not in ('GET', 'HEAD') else b''
        if not signature_ok(hub.public_key, signature, request.method, request.get_full_path(), timestamp, nonce, body):
            raise AuthenticationFailed(REFUSED)
        # A nonce is good once. Kept a little longer than the clock window, after which the timestamp refuses it.
        if not cache.add(f'hub-nonce:{hub.pk}:{nonce}', 1, MAX_SKEW_SECONDS * 2 + 60):
            raise AuthenticationFailed(REFUSED)

        Hub.objects.filter(pk=hub.pk).update(last_seen_at=timezone.now())    # no signals: not a person's change
        return AnonymousUser(), hub

    def authenticate_header(self, request):
        return 'Hub-Signature'


class IsPairedHub(BasePermission):
    def has_permission(self, request, view):
        return isinstance(request.auth, Hub)
