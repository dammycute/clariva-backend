"""Web push: a short alert on a person's phone or computer, even when Clarriva is closed.

It is switched on by the VAPID settings; with them blank nothing is sent. Each person turns it on per device
(a PushSubscription). The alert carries only a title, a short line and a page to open, never private details.
A failure to send is logged and never reaches the request that caused it.
"""
import json
import logging

from django.conf import settings

from apps.background import after_response

logger = logging.getLogger(__name__)

SNIPPET = 120


def enabled():
    return bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY)


def _short(text):
    text = ' '.join((text or '').split())
    return text if len(text) <= SNIPPET else text[:SNIPPET - 1].rstrip() + '…'


def _send(user_ids, title, body, url):
    from pywebpush import WebPushException, webpush
    from .models import PushSubscription

    payload = json.dumps({'title': _short(title), 'body': _short(body), 'url': url or '/'})
    for sub in PushSubscription.objects.filter(user_id__in=user_ids):
        try:
            webpush(
                subscription_info={'endpoint': sub.endpoint, 'keys': {'p256dh': sub.p256dh, 'auth': sub.auth}},
                data=payload,
                vapid_private_key=settings.VAPID_PRIVATE_KEY,
                vapid_claims={'sub': settings.VAPID_CONTACT},
                ttl=60 * 60 * 24,
            )
        except WebPushException as exc:
            status = getattr(exc.response, 'status_code', None)
            if status in (404, 410):          # the device unsubscribed or the browser dropped it
                sub.delete()
            else:
                logger.warning('Push failed (%s) for subscription %s', status, sub.pk)
        except Exception:
            logger.exception('Push failed for subscription %s', sub.pk)


def push_to(user_ids, title, body, url='/'):
    """Send one alert to every device of these people, after the response has gone out."""
    user_ids = [u for u in user_ids if u]
    if enabled() and user_ids:
        after_response(_send, user_ids, title, body, url)
