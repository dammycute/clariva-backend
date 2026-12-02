"""Limits on asking for and checking codes. They keep one number or address from being flooded with
codes or guessed at, and one place from doing it to everybody."""
from rest_framework.throttling import SimpleRateThrottle

from apps.base.encryption import hash_value


def submitted_target(request):
    """The phone or email in the request, lower-cased, or ''."""
    data = getattr(request, 'data', None)
    if not hasattr(data, 'get'):
        return ''
    for field in ('phone', 'email'):
        if data.get(field):
            return str(data.get(field)).strip().lower().replace(' ', '')
    return ''


class _Base(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        raise NotImplementedError


class CodeTargetThrottle(_Base):
    """Codes asked for one number or address, whoever asks."""
    scope = 'code_target'

    def get_cache_key(self, request, view):
        target = submitted_target(request)
        if not target:
            return None
        return self.cache_format % {'scope': self.scope, 'ident': hash_value(target)}


class CodeAddressThrottle(_Base):
    """Everything from one place (a school shares one address, so this is generous)."""
    scope = 'code_addr'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class CodeCheckThrottle(_Base):
    """Guesses at a code, from one place."""
    scope = 'code_check'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


SEND_LIMITS = (CodeTargetThrottle, CodeAddressThrottle)
CHECK_LIMITS = (CodeCheckThrottle,)
