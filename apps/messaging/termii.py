"""Termii's HTTP API (text messages), with no extra package. Keys come from the environment.

Codes must use the DND route (``TERMII_CHANNEL=dnd``): the generic route is for promotions and stops
at night. The sender name (``TERMII_SENDER_ID``) must be approved by Termii first."""
import json
import logging
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger('apps')


def configured():
    return bool(settings.TERMII_API_KEY and settings.TERMII_SENDER_ID)


def post_sms(e164, text):
    """(sent, provider message id). Never raises; the text and the number are never logged."""
    payload = {'to': e164.lstrip('+'), 'from': settings.TERMII_SENDER_ID, 'sms': text, 'type': 'plain',
               'channel': settings.TERMII_CHANNEL or 'dnd', 'api_key': settings.TERMII_API_KEY}
    request = Request(f"{settings.TERMII_BASE_URL.rstrip('/')}/api/sms/send", data=json.dumps(payload).encode(),
                      headers={'Content-Type': 'application/json', 'User-Agent': 'clarriva-backend'}, method='POST')
    try:
        with urlopen(request, timeout=8) as response:
            body = json.loads(response.read() or b'{}')
    except Exception as exc:
        logger.warning('Termii send failed: %s %s', type(exc).__name__, getattr(exc, 'code', ''))
        return False, ''
    message_id = str(body.get('message_id') or '')
    return bool(message_id or str(body.get('code', '')).lower() == 'ok'), message_id
