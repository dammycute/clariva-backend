"""One-time codes for email and phone. Our server makes, stores (hashed), expires and checks them.

Safety: short life; few tries; one use; a wait before a resend; limits per target and per account;
only a keyed hash is kept; a code is never logged; the same answer whether or not an account exists
(the views do that)."""
import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from apps.base.encryption import hash_value

from .models import OneTimeCode

LIFE_MINUTES = 10
MAX_TRIES = 5
RESEND_WAIT_SECONDS = 60
PER_TARGET_PER_HOUR = 5
PER_USER_PER_DAY = 10
TRIES_PER_HOUR = 10    # wrong guesses across all codes for one target, so a new code does not reset the count


def _hash(purpose, target, code):
    return hash_value(f'{purpose}:{target}:{code}')


def issue_code(purpose, target, user=None):
    """(code, reason). `reason` is '' when a code was made, else 'wait' or 'limit' and the code is ''.
    Any older code for the same purpose and target stops working."""
    target = str(target).strip().lower()
    now = timezone.now()
    recent = OneTimeCode.objects.filter(purpose=purpose, target_hash=hash_value(target))
    last = recent.first()
    if last and (now - last.created_at).total_seconds() < RESEND_WAIT_SECONDS:
        return '', 'wait'
    if recent.filter(created_at__gte=now - timedelta(hours=1)).count() >= PER_TARGET_PER_HOUR:
        return '', 'limit'
    if user is not None and OneTimeCode.objects.filter(user=user, created_at__gte=now - timedelta(days=1)).count() >= PER_USER_PER_DAY:
        return '', 'limit'
    code = f'{secrets.randbelow(10 ** 6):06d}'
    with transaction.atomic():
        recent.filter(used_at__isnull=True).update(used_at=now)           # the older codes stop working
        OneTimeCode.objects.create(purpose=purpose, target_hash=hash_value(target), user=user,
                                   code_hash=_hash(purpose, target, code), expires_at=now + timedelta(minutes=LIFE_MINUTES))
    return code, ''


def check_code(purpose, target, code):
    """True once, for the right code in time. A wrong guess uses up one of the tries."""
    target = str(target).strip().lower()
    code = str(code or '').strip()
    if not (code.isdigit() and len(code) == 6):
        return False
    with transaction.atomic():
        row = (OneTimeCode.objects.select_for_update()
               .filter(purpose=purpose, target_hash=hash_value(target), used_at__isnull=True, expires_at__gt=timezone.now())
               .first())
        if row is None or row.tries >= MAX_TRIES:
            return False
        spent = (OneTimeCode.objects.filter(purpose=purpose, target_hash=hash_value(target),
                                            created_at__gte=timezone.now() - timedelta(hours=1))
                 .aggregate(n=Sum('tries'))['n'] or 0)
        if spent >= TRIES_PER_HOUR:
            return False
        OneTimeCode.objects.filter(pk=row.pk).update(tries=F('tries') + 1)
        import hmac
        if not hmac.compare_digest(row.code_hash, _hash(purpose, target, code)):
            return False
        OneTimeCode.objects.filter(pk=row.pk).update(used_at=timezone.now())
        return True
