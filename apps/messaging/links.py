"""Single-use links that let a person choose their own password (an invitation or a reset).

No password is ever emailed. The link carries a random token; only its keyed hash is stored; it works
once and expires."""
import secrets
from datetime import timedelta

from django.utils import timezone

from apps.base.encryption import hash_value

from .models import SetPasswordToken
from .send import web_base

INVITE_DAYS = 7


def create_set_password_token(user, purpose='invite', days=INVITE_DAYS):
    """The raw token to put in a link. Any earlier unused token of the same kind stops working."""
    raw = secrets.token_urlsafe(32)
    SetPasswordToken.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(used_at=timezone.now())
    SetPasswordToken.objects.create(user=user, token_hash=hash_value(raw), purpose=purpose,
                                    expires_at=timezone.now() + timedelta(days=days))
    return raw


def set_password_link(user, raw):
    school = user.school if user.school_id else None
    return f'{web_base(school)}/set-password?token={raw}'


def read_token(raw):
    """The unused, unexpired token row for this raw token, or None."""
    row = SetPasswordToken.objects.filter(token_hash=hash_value(str(raw or '')), used_at__isnull=True, user__is_active=True,
                                          expires_at__gt=timezone.now()).select_related('user').first()
    return row
