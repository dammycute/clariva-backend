"""Send plain-text email through Resend's HTTP API, so there is no extra package.

Every caller treats a send as best effort: a mail problem must never undo the work the
email is about, so this returns False instead of raising.
"""
import json
import logging
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger('apps')


def send_email(to, subject, text, reply_to='', html='', sender_name='', idempotency_key='') -> bool:
    """Send one email to an address or a list of them. False when mail is not set up or fails.

    `html` adds an HTML version beside the text. `sender_name` replaces the display name of the
    sending address ("Queens College via Clarriva"). `idempotency_key` makes Resend ignore a repeat."""
    key = getattr(settings, 'RESEND_API_KEY', '')
    sender = (getattr(settings, 'BILLING_FROM_EMAIL', '') or getattr(settings, 'DEMO_FROM_EMAIL', '')
              or 'Clarriva <onboarding@resend.dev>')
    recipients = [to] if isinstance(to, str) else list(to or [])
    recipients = [r for r in recipients if r]
    if not (key and recipients):
        return False
    if sender_name:
        address = sender.split('<')[-1].rstrip('> ').strip()
        clean = ''.join(c for c in sender_name if c not in '<>"\r\n,;')[:80].strip()
        sender = f'{clean} <{address}>' if clean and '@' in address else sender
    payload = {'from': sender, 'to': recipients, 'subject': ' '.join(subject.split())[:200], 'text': text}
    if html:
        payload['html'] = html
    if reply_to:
        payload['reply_to'] = reply_to
    req = Request(
        'https://api.resend.com/emails', data=json.dumps(payload).encode(), method='POST',
        # Resend's firewall rejects the default Python user agent.
        headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
                 'User-Agent': 'clarriva-backend',
                 **({'Idempotency-Key': idempotency_key[:256]} if idempotency_key else {})},
    )
    try:
        urlopen(req, timeout=5).close()
        return True
    except Exception as exc:            # network, bad key, or Resend down; details stay out of the log
        logger.warning('Email failed: %s %s', type(exc).__name__, getattr(exc, 'code', ''))
        return False
