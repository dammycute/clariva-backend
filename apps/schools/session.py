"""Which session and term it is today, for a school that has not said.

Nigerian schools start the session in September. September to December is the 1st term, January to April the 2nd,
May to July the 3rd. August is the break before the next session, so it counts as the next session's 1st term.
Sign-up shows it. A school that keeps "automatic" on follows it from then on, moved by a whole number of terms
(`session_offset`) when its own calendar is a little different. See `apply_auto_session`.
"""
from datetime import date

TERMS = ["1st Term", "2nd Term", "3rd Term"]


def guess_session_and_term(today=None):
    today = today or date.today()
    month = today.month
    start = today.year if month >= 8 else today.year - 1
    term = '1st Term' if month >= 8 else '2nd Term' if month <= 4 else '3rd Term'
    return f'{start}/{start + 1}', term


def _index(session, term):
    """A running count of terms, so moving by one term across a year end is plain addition."""
    return int(session[:4]) * 3 + TERMS.index(term)


def session_for(today=None, offset=0):
    """The session and term for a date, moved by `offset` terms (negative goes back)."""
    session, term = guess_session_and_term(today)
    total = _index(session, term) + int(offset)
    start, i = divmod(total, 3)
    return f'{start}/{start + 1}', TERMS[i]


def offset_for(session, term, today=None):
    """How many terms the given session and term are from what the date says."""
    return _index(session, term) - _index(*guess_session_and_term(today))


def apply_auto_session(school, today=None):
    """Bring an automatic school's session and term up to date. Returns True when they changed.

    Called when a signed-in person's request arrives (once a day per school), and straight after settings are saved.
    """
    if not school.session_auto:
        return False
    today = today or date.today()
    session, term = session_for(today, school.session_offset)
    if (session, term) == (school.current_academic_year, school.current_term):
        return False
    school.current_academic_year, school.current_term, school.session_changed_on = session, term, today
    school.save(update_fields=['current_academic_year', 'current_term', 'session_changed_on'])
    from apps.billing.services import invalidate          # the bill is worked out per term
    invalidate(school.pk)
    return True
