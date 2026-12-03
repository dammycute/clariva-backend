"""The slow half of sending: the call to the email or text provider, run by the background worker.

`send_message` and `send_sms` check, compose and log a message at once, then (when the queue is on) hand this
half to the worker. A message that could not go for a reason that may pass (the provider is down, a timeout)
is tried again, up to three times; one the provider refused for good (a bad address, a blocked sender) is not.
"""
import logging

from .models import MessageLog

logger = logging.getLogger('apps')

MAX_ATTEMPTS = 3


class TransientDeliveryError(Exception):
    """Raised so the queue tries the message again later. Never reaches a person."""


def is_transient(reason):
    """A failure that may pass: the provider is busy or unreachable. A refusal of the message itself is not."""
    reason = (reason or '').lower()
    if reason.startswith('http_'):
        return reason.startswith('http_5') or reason.startswith('http_429')
    return not reason.startswith('no_')          # a timeout or a dropped connection, but not 'no_api_key'


def deliver_email(log_id, to, subject, text, html, reply_to, sender_name, key):
    """Send a message that is already logged as queued. Safe to run again: one that went is never sent twice."""
    from .send import _deliver
    log = MessageLog.objects.filter(pk=log_id).first()
    if log is None or log.status in ('sent', 'delivered'):
        return
    log.attempts += 1
    try:
        sent, why = _deliver(to, subject, text, html, reply_to, sender_name, key)
    except Exception as exc:                                       # never leave a message half-logged
        logger.warning('Message %s failed: %s', log.kind, type(exc).__name__)
        sent, why = False, type(exc).__name__.lower()
    if sent:
        log.status, log.reason = 'sent', ''
    elif is_transient(why) and log.attempts < MAX_ATTEMPTS:
        log.status, log.reason = 'queued', why[:80]
        log.save(update_fields=['status', 'reason', 'attempts', 'updated_at'])
        raise TransientDeliveryError(why)                          # the queue brings it back in a couple of minutes
    else:
        log.status, log.reason = 'failed', why[:80]
    log.save(update_fields=['status', 'reason', 'attempts', 'updated_at'])


def deliver_sms(log_id, number, text):
    """Send a text that is already logged as queued. Texts are not retried: the provider has no way to
    tell a repeat from a new text, so a retry after a timeout could send it twice (and cost twice)."""
    from django.conf import settings

    from . import sms, termii
    log = MessageLog.objects.filter(pk=log_id).first()
    if log is None or log.status in ('sent', 'delivered'):
        return
    log.attempts += 1
    if getattr(settings, 'MESSAGING_BACKEND', 'resend') == 'memory':
        sms.SMS_OUTBOX.append({'to': number, 'text': text, 'kind': log.kind})
        sent, provider_id = True, ''
    else:
        sent, provider_id = termii.post_sms(number, text)
    log.status, log.provider_id, log.reason = ('sent' if sent else 'failed'), provider_id, ''
    log.save(update_fields=['status', 'provider_id', 'reason', 'attempts', 'updated_at'])
