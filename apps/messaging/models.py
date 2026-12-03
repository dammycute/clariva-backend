from django.db import models

from apps.base.models import BaseUUIDModel


class MessageLog(BaseUUIDModel):
    """What was sent, to whom (masked) and what happened. Never the text, never a code."""
    kind = models.CharField(max_length=30)                      # a template id such as B3, or "code"
    channel = models.CharField(max_length=10, default='email')  # email or sms
    to_masked = models.CharField(max_length=80, blank=True)
    school = models.ForeignKey('schools.School', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    status = models.CharField(max_length=20)                    # sent, failed, skipped, delivered, bounced
    reason = models.CharField(max_length=80, blank=True)
    # A unique key makes a send safe to repeat: the same key is never sent twice.
    key = models.CharField(max_length=160, unique=True, null=True, blank=True)
    provider_id = models.CharField(max_length=80, blank=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)       # tries made by the background worker
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at',)


class SuppressedAddress(BaseUUIDModel):
    """An address that bounced or complained: we stop writing to it. Stored as a keyed fingerprint."""
    address_hash = models.CharField(max_length=64, unique=True)
    reason = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)


class OptOut(BaseUUIDModel):
    """Someone switched off one kind of optional email. Essential mail is never in here."""
    address_hash = models.CharField(max_length=64)
    category = models.CharField(max_length=30)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['address_hash', 'category'], name='unique_optout')]


class OneTimeCode(BaseUUIDModel):
    """A short code sent to an email or a phone. Only a keyed hash is kept; it is used once."""
    purpose = models.CharField(max_length=20)
    target_hash = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, null=True, blank=True, related_name='+')
    code_hash = models.CharField(max_length=64)
    tries = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-created_at',)


class SetPasswordToken(BaseUUIDModel):
    """A single-use link that lets a person choose their own password (an invitation or a reset)."""
    user = models.ForeignKey('accounts.User', on_delete=models.CASCADE, related_name='+')
    token_hash = models.CharField(max_length=64, unique=True)
    purpose = models.CharField(max_length=10)                   # invite or reset
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
