"""Sign-in and sign-up limits that still let a school computer lab through.

DRF's ``ScopedRateThrottle`` replaces a throttle class's own ``scope`` with the view's
``throttle_scope``; these views set none, so the old ``AuthRateThrottle`` allowed every
request. A plain limit per address is also wrong: forty students behind one school router
must all be able to sign in, while one account must not be guessed forever.

So there are these limits, checked in this order. The first one that is full stops the
request, and **a stopped request is not counted by the limits after it**:

* **name + address, per minute** — the tight one; stops quick guessing from one place.
* **name + address, per hour** — stops patient guessing from one place. It is lower than
  the account-wide ceiling, so one address alone can never fill that ceiling.
* **address** — a generous ceiling for all sign-in traffic from one place.
* **name, any address** — a high ceiling, so a guess spread over many addresses is still
  stopped. The trade-off: someone using several addresses can still make a real name wait
  for up to an hour.

The submitted name is kept as a keyed fingerprint (``hash_value``), never as typed text,
so no email or admission number appears in the cache.
"""
from rest_framework.throttling import BaseThrottle, SimpleRateThrottle

from apps.base.encryption import hash_value

# Both sign-in endpoints take a different field name for the same thing.
NAME_FIELDS = ('email', 'student_id')


def submitted_name(request):
    """The login name in the request body, lower-cased, or '' when there is none."""
    try:
        data = request.data
    except Exception:                      # a broken body is the view's problem, not ours
        return ''
    if not hasattr(data, 'get'):
        return ''
    for field in NAME_FIELDS:
        value = data.get(field)
        if value:
            return str(value).strip().lower()
    return ''


class _FingerprintedThrottle(SimpleRateThrottle):
    """A throttle whose cache key is built here, not by the default user/address key."""

    def get_cache_key(self, request, view):
        raise NotImplementedError


class AuthNameThrottle(_FingerprintedThrottle):
    """One name tried from one address."""

    scope = 'auth_name'

    def get_cache_key(self, request, view):
        name = submitted_name(request)
        if not name:
            return None                    # the address ceiling still covers this request
        return self.cache_format % {
            'scope': self.scope,
            'ident': f'{hash_value(name)}:{self.get_ident(request)}',
        }


class AuthNameHourThrottle(AuthNameThrottle):
    """The same pair over an hour, kept below the account-wide ceiling."""

    scope = 'auth_name_hour'


class AuthAddressThrottle(_FingerprintedThrottle):
    """All sign-in and sign-up traffic from one address."""

    scope = 'auth_addr'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class AuthNameEverywhereThrottle(_FingerprintedThrottle):
    """One name tried from any address. High, and the reason is in the module docstring."""

    scope = 'auth_name_all'

    def get_cache_key(self, request, view):
        name = submitted_name(request)
        if not name:
            return None
        return self.cache_format % {'scope': self.scope, 'ident': hash_value(name)}


class PublicAddressThrottle(_FingerprintedThrottle):
    """Public pages a whole lab loads at once: school lookup and token refresh."""

    scope = 'public'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class SignupAddressThrottle(_FingerprintedThrottle):
    """New-school sign-up from one address.

    Unlike sign-in, no computer lab signs up many schools at once, so this one is
    tight: a real school registers once. The name limits above still apply too.
    """

    scope = 'signup_addr'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class _InOrder(BaseThrottle):
    """Applies several limits one after another and stops at the first full one.

    DRF's own list of throttles asks every one of them, even after one has refused, and the
    ones that still have room count the refused request. That let one address fill the
    account-wide ceiling and lock the real person out.
    """

    limits = ()

    def allow_request(self, request, view):
        for limit in self.limits:
            throttle = limit()
            if not throttle.allow_request(request, view):
                self._wait = throttle.wait()
                return False
        return True

    def wait(self):
        return getattr(self, '_wait', None)


class SignInThrottle(_InOrder):
    limits = (AuthNameThrottle, AuthNameHourThrottle, AuthAddressThrottle, AuthNameEverywhereThrottle)


class SignUpThrottle(_InOrder):
    limits = (SignupAddressThrottle, AuthNameEverywhereThrottle)
