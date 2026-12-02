"""Tell the owner about a new demo request by email, through Resend's HTTP API."""
import logging

from django.conf import settings

from apps.messaging import events

logger = logging.getLogger('apps')


def recipients():
    """Who hears about a new request: DEMO_NOTIFY_EMAIL (a comma-separated list) when set,
    otherwise the platform admins, whose addresses are already in the database. A request
    that is saved but silently unheard is the bug this avoids."""
    configured = [a.strip() for a in (settings.DEMO_NOTIFY_EMAIL or '').split(',') if a.strip()]
    if configured:
        return configured
    from apps.accounts.models import User
    return list(User.objects.filter(role='super_admin', is_active=True).exclude(email='')
                .values_list('email', flat=True))


def notify(lead) -> bool:
    """Tell the team about a new request (P1) and thank the enquirer if they gave a real email (P2). Returns
    False, and never raises, if it is not set up or fails: the request is already saved."""
    to = recipients()
    if not to:
        logger.warning('Demo request %s saved but nobody is set to be emailed', lead.pk)
        return False
    told = events.demo_request(lead, to)
    events.demo_received(lead)
    return told
