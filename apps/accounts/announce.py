"""What goes out when a school signs up. A plain function with simple arguments, so the queue can run it."""
import logging

from apps.messaging import events
from apps.messaging.codes import LIFE_MINUTES
from apps.messaging.send import send_message

logger = logging.getLogger(__name__)


def announce_new_school(user_id, code):
    """The welcome, the owner's alerts and the email-confirmation code. Each one may fail on its own."""
    from .models import User
    user = User.objects.select_related('school').filter(pk=user_id).first()
    if user is None or user.school is None:
        return
    try:
        from apps.billing.term_dates import alert_new_school
        alert_new_school(user.school)
    except Exception:                      # the school is created; a failed alert must not undo that
        logger.exception('Could not send the new-school term date alert')
    events.safely(events.welcome, user.school, user)                                   # B1
    events.safely(events.school_event, user.school, 'New school', 'registered on Clarriva')   # P3
    if code:
        events.safely(send_message, 'A1', user.email, {'code': code, 'minutes': str(LIFE_MINUTES),
                                                      'first_name': user.first_name}, school=user.school)
