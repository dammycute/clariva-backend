"""Text messages through Termii: one-time codes, and the short family messages the school allows (D16).

The platform pays, so there is a daily cap and an alert when it is reached. Texts carry no password and
no link that grants access. A code is never written to the log."""
import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from . import termii
from .catalog import CATALOG
from .models import MessageLog
from .phone import mask_phone, normalize_phone
from .send import MessageError, _Strict, _clean, send_message

logger = logging.getLogger('apps')
SMS_OUTBOX = []          # the 'memory' backend (tests) keeps every text here


def sent_today():
    return MessageLog.objects.filter(channel='sms', status__in=('sent', 'delivered', 'queued'),
                                     created_at__date=timezone.localdate()).count()


def _alert_cap():
    """Tell the platform team once a day that the cap was reached (P5)."""
    flag = f'sms-cap-alert:{timezone.localdate()}'
    if cache.add(flag, True, 60 * 60 * 24) and settings.PLATFORM_ALERT_EMAIL:
        send_message('P5', settings.PLATFORM_ALERT_EMAIL,
                     {'what': 'Text messages (daily limit reached)', 'date': timezone.localdate().strftime('%d %b %Y'),
                      'detail': f'The limit is {settings.TERMII_DAILY_CAP} a day. Codes and texts wait until tomorrow.'},
                     key=flag)


def send_sms(kind, phone, text, *, school=None, key=None):
    """Send one text. Returns 'sent', 'failed', 'duplicate' or 'skipped_<why>'."""
    number = normalize_phone(phone)
    if number is None:
        return 'skipped_number'
    memory = getattr(settings, 'MESSAGING_BACKEND', 'resend') == 'memory'
    if not memory and not termii.configured():
        return 'skipped_not_configured'
    if key:
        log, created = MessageLog.objects.get_or_create(
            key=key[:160], defaults=dict(kind=kind, channel='sms', to_masked=mask_phone(number), school=school, status='queued'))
        if not created and log.status in ('sent', 'delivered', 'queued'):
            return 'duplicate'
    else:
        log = None
    if sent_today() >= settings.TERMII_DAILY_CAP:
        _alert_cap()
        if log is not None:
            log.status, log.reason = 'skipped', 'daily_cap'
            log.save(update_fields=['status', 'reason', 'updated_at'])
        else:
            MessageLog.objects.create(kind=kind, channel='sms', to_masked=mask_phone(number), school=school,
                                      status='skipped', reason='daily_cap')
        return 'skipped_daily_cap'
    from .send import _defer
    if _defer():
        if log is None:
            log = MessageLog.objects.create(kind=kind, channel='sms', to_masked=mask_phone(number), school=school, status='queued')
        else:
            log.status = 'queued'
            log.save(update_fields=['status', 'updated_at'])
        from apps.background import after_response
        from .delivery import deliver_sms
        after_response(deliver_sms, str(log.pk), number, text)
        return 'queued'
    if memory:
        SMS_OUTBOX.append({'to': number, 'text': text, 'kind': kind})
        sent, provider_id = True, ''
    else:
        sent, provider_id = termii.post_sms(number, text)
    status = 'sent' if sent else 'failed'
    if log is None:
        log = MessageLog(kind=kind, channel='sms', to_masked=mask_phone(number), school=school)
    log.status, log.provider_id = status, provider_id
    log.save()
    return status


def send_code_sms(phone, code, minutes=10):
    """A one-time code as a text. Never logs the code."""
    text = CATALOG['A1'].sms.format(code=code, minutes=minutes)
    return send_sms('code', phone, text)


def send_family_sms(template_id, phone, context, *, school, key=None):
    """A short family message (fee receipt, reminder, report cards ready ...). Off until the school turns on
    both its text messages and that kind of message; a person can still stop it."""
    template = CATALOG[template_id]
    if not template.sms:
        raise MessageError(f'{template_id} has no text version')
    settings_on = (school.message_settings or {}) if school is not None else {}
    if template.essential is False and not (settings_on.get('sms') and settings_on.get(template.category)):
        return 'skipped_school_switched_off'
    if template.essential and not settings_on.get('sms'):
        return 'skipped_school_switched_off'
    ctx = {k: _clean(v) for k, v in context.items()}
    ctx.setdefault('school_name', school.name if school is not None else '')
    text = template.sms.format_map(_Strict(ctx))
    return send_sms(template_id, phone, text, school=school, key=key)
