"""The one way to send a message. Callers say WHICH message (a catalogue id) and give the values.

What this layer does for every send:
* checks the values the template needs are all there;
* never writes to a made-up address (the system makes addresses for students, parents and some staff),
  nor to one that bounced;
* honours the person's and the school's choices for OPTIONAL mail (essential mail always goes);
* is safe to repeat: a send with a key that was already sent is skipped;
* sends the work AFTER it is saved, and a failed send never undoes anything (it returns a status);
* logs the kind, a masked address, the status and the time, never the text.
"""
import logging
import re

from django.conf import settings
from django.core import signing
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

from apps.base.encryption import hash_value
from apps.base.mail import send_email_detailed

from .catalog import CATALOG, WHY, HELP
from .layout import render
from .models import MessageLog, OptOut, SuppressedAddress

logger = logging.getLogger('apps')

OUTBOX = []          # the 'memory' backend (tests) keeps every message here instead of sending it
FAMILY_CATEGORIES = ('school_life', 'fees')   # optional mail to families: off until the school turns it on


class MessageError(Exception):
    """A message was asked for with something missing. A programming error, not a runtime one."""


def mask(address):
    local, _, domain = str(address or '').partition('@')
    return f'{local[:1]}***@{domain}' if domain else f'{local[:1]}***'


def platform_domain():
    return (getattr(settings, 'PLATFORM_DOMAIN', '') or 'clarriva.com').strip().lower()


def made_up_address(address):
    """Addresses the system itself makes: <something>@<school>.<platform domain>, and the old parent ones."""
    domain = str(address or '').rsplit('@', 1)[-1].lower()
    return domain.endswith('.' + platform_domain()) or domain == 'parent.clariva.ng'


def can_receive_email(address):
    """A real address that has not bounced. 'Can receive email' is its own fact, never assumed."""
    address = str(address or '').strip().lower()
    try:
        validate_email(address)
    except ValidationError:
        return False
    if made_up_address(address):
        return False
    return not SuppressedAddress.objects.filter(address_hash=hash_value(address)).exists()


def web_base(school=None):
    if school is not None and getattr(school, 'portal_url', ''):
        return school.portal_url.rstrip('/')
    return (settings.WEB_BASE_URL or f'https://{platform_domain()}').rstrip('/')


def link(school, path=''):
    """A link into the web app, on the school's own address when there is a school."""
    return f"{web_base(school)}/{str(path).lstrip('/')}"


def optout_token(address, category):
    return signing.dumps({'a': hash_value(str(address).lower()), 'c': category}, salt='optout')


def read_optout_token(token):
    data = signing.loads(token, salt='optout', max_age=60 * 60 * 24 * 365)
    return data['a'], data['c']


def allowed(template, address, school):
    """(ok, reason). Essential mail always goes; optional mail respects the person and the school."""
    if template.essential:
        return True, ''
    if OptOut.objects.filter(address_hash=hash_value(str(address).lower()), category=template.category).exists():
        return False, 'opted_out'
    if template.why == 'family' and template.category in FAMILY_CATEGORIES:
        if school is None or not (school.message_settings or {}).get(template.category):
            return False, 'school_switched_off'
    return True, ''


class _Strict(dict):
    def __missing__(self, key):
        raise MessageError(f'missing value: {key}')


def _fill(text, ctx):
    return text.format_map(_Strict(ctx))


def _clean(value):
    """One line, no control characters: a value cannot add lines to a subject."""
    return re.sub(r'[\r\n\t]+', ' ', str(value)).strip()


def compose(template_id, context, school=None, address=''):
    """(subject, html, text) for one message. Raises MessageError when a value is missing."""
    template = CATALOG[template_id]
    ctx = {k: _clean(v) for k, v in context.items()}
    ctx.setdefault('school_name', school.name if school is not None else '')
    ctx.setdefault('minutes', '10')
    missing = [n for n in template.needed if n not in ctx and n != 'school_name']
    if missing:
        raise MessageError(f'{template_id} needs: {", ".join(sorted(missing))}')
    first = ctx.get('first_name', '')
    spec = {
        'subject': _fill(template.subject, ctx),
        'preview': _fill(template.preview, ctx),
        'greeting': f'Hello {first},' if first else 'Hello,',
        'paragraphs': [_fill(p, ctx) for p in template.paragraphs],
        'details': [(label, _fill(value, ctx)) for label, value in template.details],
        'button': (template.button[0], ctx[template.button[1]]) if template.button else None,
        'safety': template.safety,
        'why': _fill(WHY[template.why], ctx) if '{school_name}' not in WHY[template.why] or ctx['school_name']
        else 'You are getting this because of your Clarriva account.',
        'help': HELP,
    }
    if not template.essential and address:
        spec['optional_note'] = ('To stop this kind of email, open: '
                                 f"{link(school, '/unsubscribe?token=' + optout_token(address, template.category))}")
    html, text = render(spec, school=school if template.audience == 'school' else None)
    return spec['subject'], html, text


def _sender_name(template, school):
    return f'{school.name} via Clarriva' if template.audience == 'school' and school is not None else 'Clarriva'


def _reply_to(template, school, explicit):
    if explicit:
        return explicit
    if template.audience == 'school' and school is not None:
        from apps.accounts.models import User
        owner = User.objects.filter(school=school, role='school_admin', is_active=True).exclude(email='').first()
        return owner.email if owner and can_receive_email(owner.email) else ''
    return getattr(settings, 'SUPPORT_EMAIL', '') or ''


def _deliver(to, subject, text, html, reply_to, sender_name, key):
    if getattr(settings, 'MESSAGING_BACKEND', 'resend') == 'memory':
        OUTBOX.append({'to': to, 'subject': subject, 'text': text, 'html': html, 'reply_to': reply_to,
                       'from_name': sender_name, 'key': key})
        return True, ''
    return send_email_detailed(to, subject, text, reply_to=reply_to, html=html, sender_name=sender_name,
                               idempotency_key=key or '')


def _defer():
    """True when a background worker does the delivery (TASK_BACKEND=queue), so a request never waits on the provider."""
    return getattr(settings, 'TASK_BACKEND', 'thread') == 'queue'


def send_message(template_id, to, context, *, school=None, key=None, reply_to=''):
    """Send one message. Returns 'sent', 'queued' (the worker will send it), 'duplicate', 'failed' or
    'skipped_<why>'. Never raises for a send problem (the work the message is about must stand); a missing
    value raises MessageError."""
    template = CATALOG[template_id]
    address = str(to or '').strip().lower()
    if not can_receive_email(address):
        _log(template, address, school, 'skipped', 'address', key=None)
        return 'skipped_address'
    ok, why = allowed(template, address, school)
    if not ok:
        _log(template, address, school, 'skipped', why, key=None)
        return f'skipped_{why}'
    subject, html, text = compose(template_id, context, school, address)   # raises MessageError if a value is missing

    log = None
    if key:
        log, created = MessageLog.objects.get_or_create(
            key=key[:160], defaults=dict(kind=template.id, channel='email', to_masked=mask(address), school=school, status='queued'))
        if not created and (log.status in ('sent', 'delivered') or (log.status == 'queued' and _defer())):
            return 'duplicate'
    if _defer():
        if log is None:
            log = MessageLog.objects.create(kind=template.id, channel='email', to_masked=mask(address), school=school, status='queued')
        else:
            log.status, log.reason = 'queued', ''
            log.save(update_fields=['status', 'reason', 'updated_at'])
        from apps.background import after_response
        from .delivery import deliver_email
        after_response(deliver_email, str(log.pk), address, subject, text, html,
                       _reply_to(template, school, reply_to), _sender_name(template, school), key)
        return 'queued'
    try:
        sent, why = _deliver(address, subject, text, html, _reply_to(template, school, reply_to),
                             _sender_name(template, school), key)
    except Exception as exc:                       # a mail problem must never undo the work it is about
        logger.warning('Message %s failed: %s', template_id, type(exc).__name__)
        sent, why = False, type(exc).__name__.lower()
    status = 'sent' if sent else 'failed'
    reason = '' if sent else why             # why it failed, so a school can be told (see the email_check command)
    if log is not None:
        log.status, log.reason = status, reason[:80]
        log.save(update_fields=['status', 'reason', 'updated_at'])
    else:
        _log(template, address, school, status, reason, key=None)
    return status


def _log(template, address, school, status, reason, key):
    MessageLog.objects.create(kind=template.id, channel='email', to_masked=mask(address), school=school,
                              status=status, reason=reason[:80], key=key)


def send_to_many(template_id, recipients, context, *, school=None, key_prefix=None, **kw):
    """The same message to several people, each with their own key so a repeat skips the ones done."""
    out = {}
    for address in dict.fromkeys(a for a in recipients if a):
        out[address] = send_message(template_id, address, context, school=school,
                                    key=f'{key_prefix}:{hash_value(address.lower())[:16]}' if key_prefix else None, **kw)
    return out
