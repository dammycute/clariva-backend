"""Emails around billing: a receipt after a payment, and the reminders before a new term.

The wording and layout are in apps.messaging (B3, B6, B7, B8). Every send is best effort: a mail problem
must never lose or undo a payment."""
from apps.messaging import events


def admin_email(school):
    from apps.accounts.models import User
    user = User.objects.filter(school=school, role='school_admin').exclude(email='').first()
    return user.email if user else ''


def send_receipt(payment):
    return events.payment_received(payment)


def send_reminder(school, kind, days):
    return events.term_reminder(school, kind, days)
