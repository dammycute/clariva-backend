"""Delivery reports from Termii (signed), and a person stopping an optional kind of email."""
import hashlib
import hmac
import json

from django.conf import settings
from django.core import signing
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import MessageLog, OptOut
from .send import read_optout_token
from .throttling import CodeAddressThrottle

FINAL = ('delivered', 'bounced')
DELIVERED = {'delivered', 'delivrd', 'sent_delivered'}
FAILED = {'failed', 'undelivered', 'rejected', 'expired', 'blocked', 'dnd_blocked'}


def valid_signature(secret, body, header):
    """True when the header is the HMAC SHA512 of the exact body with our secret. An empty secret
    never matches: an unsigned report is never believed."""
    if not (secret and header):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected.encode(), str(header).strip().lower().encode())


class TermiiWebhookView(APIView):
    """A delivery report. Checks the signature first, ignores repeats, and only moves a message forward."""
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = ()

    def post(self, request):
        if not valid_signature(settings.TERMII_WEBHOOK_SECRET, request.body, request.headers.get('X-Termii-Signature')):
            return Response({'detail': 'Not allowed.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            data = json.loads(request.body or b'{}')
        except ValueError:
            return Response({'detail': 'Not understood.'}, status=status.HTTP_400_BAD_REQUEST)
        if isinstance(data.get('data'), dict):
            data = {**data, **data['data']}
        provider_id = str(data.get('message_id') or data.get('id') or '')
        outcome = str(data.get('status') or data.get('event') or '').strip().lower().replace(' ', '_')
        row = MessageLog.objects.filter(provider_id=provider_id, channel='sms').first() if provider_id else None
        if row is not None and row.status not in FINAL:
            if outcome in DELIVERED:
                row.status = 'delivered'
            elif outcome in FAILED:
                row.status, row.reason = 'bounced', outcome[:80]
            else:
                return Response({'ok': True})
            row.save(update_fields=['status', 'reason', 'updated_at'])
        return Response({'ok': True})            # always 200 for a signed report, so Termii does not keep retrying


class UnsubscribeView(APIView):
    """Stop one kind of optional email. The link carries a signed fingerprint of the address, not the address."""
    permission_classes = (permissions.AllowAny,)
    authentication_classes = ()
    throttle_classes = (CodeAddressThrottle,)

    def post(self, request):
        try:
            address_hash, category = read_optout_token(str(request.data.get('token') or ''))
        except signing.BadSignature:
            return Response({'detail': 'This link is not valid any more.'}, status=status.HTTP_400_BAD_REQUEST)
        OptOut.objects.get_or_create(address_hash=address_hash, category=category)
        return Response({'detail': 'You will not get this kind of email any more.', 'category': category})
