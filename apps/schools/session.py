"""Which session and term it is today, for a school that has not said.

Nigerian schools start the session in September. September to December is the 1st term, January to April the 2nd,
May to July the 3rd. August is the break before the next session, so it counts as the next session's 1st term.
It is only a starting guess: sign-up shows it and the school can change it.
"""
from datetime import date


def guess_session_and_term(today=None):
    today = today or date.today()
    month = today.month
    start = today.year if month >= 8 else today.year - 1
    term = '1st Term' if month >= 8 else '2nd Term' if month <= 4 else '3rd Term'
    return f'{start}/{start + 1}', term
