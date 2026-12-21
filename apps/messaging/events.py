"""One function per thing that happens, each sending the right message to the right people.

Callers (views, jobs, signals) just say what happened; who is told, with which wording and how often is
decided here and in the catalogue. Every function is safe to call twice (each send has a key), never
raises for a send problem, and returns True when somebody was (or already had been) told.

Family mail (report cards, bills, announcements ...) goes only to real addresses, only when the school has
switched that kind on, and never to the addresses the system makes for students and parents."""
import hashlib
import logging
from decimal import Decimal

from django.conf import settings
from django.utils import timezone

from .links import INVITE_DAYS, set_password_link
from .send import can_receive_email, link, send_message, send_to_many


logger = logging.getLogger('apps')


def safely(function, *args, **kwargs):
    """Run a message function so that ANY problem is logged and swallowed: the work a message is about
    (a payment, a release, a reset) must stand even when the mail does not go."""
    try:
        return function(*args, **kwargs)
    except Exception:
        logger.exception('A message could not be sent (%s)', getattr(function, '__name__', 'message'))
        return False


def _h(*parts):
    """A short stable fingerprint, so a key is the same in every process (Python's hash() is not)."""
    return hashlib.sha1('|'.join(map(str, parts)).encode(), usedforsecurity=False).hexdigest()[:16]


def _today():
    return timezone.localdate().strftime('%d %b %Y')


def _naira(kobo):
    return f'₦{int(kobo) // 100:,}'


def _ngn(amount):
    """School fees are kept in naira (not kobo), with kobo shown only when there are some."""
    amount = Decimal(str(amount))
    return f'₦{amount:,.0f}' if amount == amount.to_integral() else f'₦{amount:,.2f}'


def _told(result):
    """True if at least one message went out or had already gone out."""
    values = result.values() if isinstance(result, dict) else [result]
    return any(v in ('sent', 'duplicate') for v in values)


def _name(user):
    return user.get_full_name() or user.email


def school_admin_emails(school):
    from apps.accounts.models import User
    emails = User.objects.filter(school=school, role='school_admin', is_active=True).exclude(email='').values_list('email', flat=True)
    return [e for e in emails if can_receive_email(e)]


def _to_admins(template, school, ctx, key):
    return _told(send_to_many(template, school_admin_emails(school), ctx, school=school, key_prefix=key))


def _platform_team():
    return [a.strip() for a in (settings.PLATFORM_ALERT_EMAIL or '').split(',') if a.strip()]


# ------------------------------------------------------------------ account and security (A)

def password_changed(user):                                                   # A3
    if not user.email:
        return False
    return _told(send_message('A3', user.email, {'date': _today(), 'first_name': user.first_name},
                              school=user.school if user.school_id else None))


def password_reset_by_other(user, by_user, key=None):                         # A5
    if not user.email:
        return False
    return _told(send_message('A5', user.email, {'by_name': _name(by_user), 'link': link(user.school, 'login'),
                                                 'first_name': user.first_name}, school=user.school if user.school_id else None, key=key))


def staff_invited(user, invited_by, raw_token):                               # A6
    return _told(send_message('A6', user.email, {
        'invited_by': _name(invited_by), 'days': str(INVITE_DAYS), 'email': user.email,
        'link': set_password_link(user, raw_token), 'first_name': user.first_name}, school=user.school, key=f'invite:{user.pk}:{raw_token[:12]}'))


def invitation_reminder(user, raw_token):                                     # A7
    return _told(send_message('A7', user.email, {
        'days': str(INVITE_DAYS), 'link': set_password_link(user, raw_token), 'first_name': user.first_name},
        school=user.school, key=f'invite-nudge:{user.pk}:{timezone.localdate()}'))


def invitations_summary(school, names):                                       # A7S
    if not names:
        return False
    return _to_admins('A7S', school, {'count': str(len(names)), 'names': ', '.join(names[:10]),
                                      'link': link(school, 'dashboard/teachers')}, f'invite-summary:{school.pk}:{timezone.localdate()}')


def role_changed(user, by_user, role):                                        # A8
    return _told(send_message('A8', user.email, {'role': role, 'by_name': _name(by_user), 'date': _today(),
                                                 'link': link(user.school, 'login'), 'first_name': user.first_name}, school=user.school))


def access_changed(user, on):                                                 # A9
    if not (user.email and user.school_id):
        return False
    return _told(send_message('A9', user.email, {'switched': 'on' if on else 'off', 'date': _today(), 'first_name': user.first_name},
                              school=user.school, key=f'access:{user.pk}:{"on" if on else "off"}:{timezone.localdate()}'))


def platform_admin_invited(user, invited_by, raw_token):                      # A10
    return _told(send_message('A10', user.email, {
        'invited_by': _name(invited_by), 'days': str(INVITE_DAYS), 'email': user.email,
        'link': set_password_link(user, raw_token), 'first_name': user.first_name}, key=f'a10:{user.pk}:{raw_token[:12]}'))


def failed_signins(user, count):                                              # A11
    return _told(send_message('A11', user.email, {'count': str(count), 'link': link(user.school if user.school_id else None, 'login'),
                                                  'first_name': user.first_name}, school=user.school if user.school_id else None,
                              key=f'a11:{user.pk}:{timezone.localdate()}'))


# ------------------------------------------------------------------ registration and subscription (B)

def welcome(school, owner):                                                   # B1
    return _told(send_message('B1', owner.email, {'portal_url': school.portal_url or link(school), 'link': link(school, 'dashboard'),
                                                  'first_name': owner.first_name}, school=school, key=f'welcome:{school.pk}'))


def unpaid_nudge(school):                                                     # B2
    return _to_admins('B2', school, {'link': link(school, 'dashboard/pay')}, f'unpaid:{school.pk}:{timezone.localdate()}')


def payment_received(payment):                                                # B3 (+ P3 for the team)
    school = payment.school
    ok = _to_admins('B3', school, {
        'amount': _naira(payment.amount), 'term': payment.term, 'year': payment.academic_year, 'reference': payment.reference,
        'date': f'{payment.access_until:%d %b %Y}', 'places': str(payment.blocks_after * 50 + 10),
        'link': link(school, 'dashboard/billing')}, f'receipt:{payment.reference}')
    school_event(school, 'School paid', 'paid for the term', key=f'p3-paid:{payment.reference}')
    return ok


def payment_failed(school, reference):                                        # B4
    return _to_admins('B4', school, {'reference': reference, 'link': link(school, 'dashboard/billing')}, f'failed:{reference}')


def next_term_open(school, term, year):                                       # B5
    return _to_admins('B5', school, {'term': term, 'year': year, 'link': link(school, 'dashboard/billing')}, f'open:{school.pk}:{year}:{term}')


def term_reminder(school, kind, days):                                        # B6, B7, B8
    template = {'renewal': 'B6', 'started': 'B7'}.get(kind, 'B8')
    return _to_admins(template, school, {'days': str(days), 'link': link(school, 'dashboard/billing')},
                      f'reminder:{school.pk}:{kind}:{days}:{timezone.localdate()}')


def access_limited(school, access_until):                                     # B9 (once for each lapse)
    return _to_admins('B9', school, {'link': link(school, 'dashboard/billing')}, f'limited:{school.pk}:{access_until}')


def access_restored(school):                                                  # B9R
    return _to_admins('B9R', school, {'link': link(school, 'dashboard')}, f'restored:{school.pk}:{timezone.localdate()}')


def places_warning(school, students, limit):                                  # B10, B10F
    left = max(limit - students, 0)
    template = 'B10F' if left == 0 else 'B10'
    return _to_admins(template, school, {'limit': str(limit), 'students': str(students), 'left': str(left),
                                         'link': link(school, 'dashboard/billing')}, f'places:{school.pk}:{template}:{limit}')


def cover_changed(school, change, places):                                    # B11
    return _to_admins('B11', school, {'change': change, 'places': str(places), 'link': link(school, 'dashboard/billing')},
                      f'cover:{school.pk}:{timezone.now().isoformat()}')


def payment_corrected(school, reference, amount_kobo, change):                # B12
    return _to_admins('B12', school, {'reference': reference, 'amount': _naira(amount_kobo), 'change': change,
                                      'link': link(school, 'dashboard/billing')}, f'correction:{reference}:{change[:20]}')


def school_suspended(school):                                                 # B13
    return _to_admins('B13', school, {'date': _today()}, f'suspended:{school.pk}:{timezone.localdate()}')


def school_restored(school):                                                  # B13R
    return _to_admins('B13R', school, {'date': _today(), 'link': link(school, 'dashboard')}, f'restored-school:{school.pk}:{timezone.localdate()}')


# ------------------------------------------------------------------ setup and data (D)

def setup_nudge(school, done, total, next_step):                              # D1
    return _to_admins('D1', school, {'done': str(done), 'total': str(total), 'next_step': next_step,
                                     'link': link(school, 'dashboard')}, f'setup:{school.pk}:{done}')


def import_finished(record):                                                  # D2
    user = record.created_by
    if user is None or not user.email:
        return False
    stopped = record.failed_count > 0 or record.status != 'done'
    outcome = 'stopped with some people not added' if stopped else 'finished'
    return _told(send_message('D2', user.email, {
        'created': str(record.created_count), 'failed': str(record.failed_count), 'outcome': outcome,
        'link': link(record.school, 'dashboard/students'), 'first_name': user.first_name}, school=record.school, key=f'import:{record.pk}'))


def backup_downloaded(school, by_user):                                       # D3
    return _to_admins('D3', school, {'by_name': _name(by_user), 'date': _today()}, f'backup:{school.pk}:{timezone.now().isoformat()}')


# ------------------------------------------------------------------ school life (E) and fees (F)

def _families(student):
    """Real addresses for one student's family: the guardian email on record, and a parent login with a real email."""
    from apps.accounts.models import User
    emails = []
    profile = getattr(student, 'student_profile', None)
    if profile and profile.guardian_email:
        emails.append(str(profile.guardian_email))
    emails += list(User.objects.filter(role='parent', ward_links__student=student).exclude(email='').values_list('email', flat=True))
    return [e for e in dict.fromkeys(e.lower() for e in emails) if can_receive_email(e)]


def _family_phones(student):
    profile = getattr(student, 'student_profile', None)
    return [str(profile.guardian_phone)] if profile and profile.guardian_phone else []


def _tell_family(template, student, school, ctx, key):
    from . import sms
    ctx = {**ctx, 'student_first_name': student.first_name, 'link': ctx.get('link') or link(school, 'login')}
    told = False
    for address in _families(student):
        told |= _told(send_message(template, address, ctx, school=school, key=f'{key}:{address}'))
    for phone in _family_phones(student):
        result = sms.send_family_sms(template, phone, ctx, school=school, key=f'{key}:sms:{phone}')
        told |= result in ('sent', 'duplicate')
    return told


def report_cards_released(school, term, year, students):                      # E1
    count = 0
    for student in students:
        count += _tell_family('E1', student, school, {'term': term, 'year': year}, f'cards:{student.pk}:{year}:{term}')
    return count


def announcement(school, title, body, students):                              # E2
    return sum(_tell_family('E2', s, school, {'title': title, 'body': body}, f'announce:{_h(title, body)}:{timezone.localdate()}:{s.pk}') for s in students)


def marks_waiting(school, principal_emails, count):                           # E3
    return _told(send_to_many('E3', principal_emails, {'count': str(count), 'link': link(school, 'principal/grades')},
                              school=school, key_prefix=f'marks-waiting:{school.pk}:{timezone.localdate()}'))


def marks_returned(teacher, by_user, subject, class_name, term, action, note=''):   # E4
    if not teacher.email:
        return False
    return _told(send_message('E4', teacher.email, {
        'subject': subject, 'action': action, 'class_name': class_name, 'term': term, 'by_name': _name(by_user),
        'note': note or 'No note was left.', 'link': link(teacher.school, 'teacher/grades'), 'first_name': teacher.first_name},
        school=teacher.school, key=f'marks-back:{teacher.pk}:{subject}:{class_name}:{timezone.now().isoformat()}'))


def marks_returned_for(subject, cls, by_user, action, term, note=''):          # E4, to whoever teaches it
    """Tell the teacher or teachers of this subject in this class that their marks were sent back or reopened."""
    from apps.classes.models import TeachingAssignment
    teachers = {t.pk: t for t in (a.teacher for a in TeachingAssignment.objects.filter(subject=subject, class_group=cls).select_related('teacher'))}
    if not teachers and subject.teacher_id:
        teachers = {subject.teacher_id: subject.teacher}
    return any([marks_returned(t, by_user, subject.name, cls.name, term, action, note) for t in teachers.values()])


def results_released(school, title, students):                                # E5
    return sum(_tell_family('E5', s, school, {'title': title}, f'results:{_h(title)}:{timezone.localdate()}:{s.pk}') for s in students)


def exam_changed(school, title, action, when, minutes, students):             # E6
    return sum(_tell_family('E6', s, school, {'title': title, 'action': action, 'date': when, 'minutes': str(minutes)},
                            f'exam:{_h(title, when)}:{timezone.localdate()}:{s.pk}') for s in students)


def repeated_absence(school, student, days):                                  # E7
    return _tell_family('E7', student, school, {'days': str(days)}, f'absent:{student.pk}:{timezone.localdate()}')


def fee_bill(school, student, fee, amount, due):                              # F1
    return _tell_family('F1', student, school, {'fee': fee, 'amount': _ngn(amount), 'date': due}, f'bill:{student.pk}:{fee}:{due}')


def payment_recorded(school, student, amount, balance, reference):            # F2
    return _tell_family('F2', student, school, {'amount': _ngn(amount), 'date': _today(), 'balance': _ngn(balance)},
                        f'paid:{reference}')


def payment_reversed(school, student, amount, balance, reference):            # F3
    return _tell_family('F3', student, school, {'amount': _ngn(amount), 'balance': _ngn(balance),
                                                'change': 'it was reversed'}, f'reversed:{reference}')


def fee_reminder(school, student, balance, due):                              # F4
    return _tell_family('F4', student, school, {'balance': _ngn(balance), 'date': due}, f'reminder-fee:{student.pk}:{due}:{timezone.localdate()}')


# ------------------------------------------------------------------ platform team and sales (P)

def demo_request(lead, recipients):                                           # P1
    return _told(send_to_many('P1', recipients, {
        'school': lead.school_name, 'name': lead.name, 'role': lead.get_role_display(), 'phone': lead.phone,
        'email': lead.email or 'not given', 'students': str(lead.students) if lead.students else 'not given',
        'message': lead.message or '(no message)'}, key_prefix=f'demo:{lead.pk}', reply_to=lead.email or ''))


def demo_received(lead):                                                      # P2
    if not (lead.email and can_receive_email(lead.email)):
        return False
    return _told(send_message('P2', lead.email, {'school': lead.school_name, 'first_name': (lead.name or '').split(' ')[0]},
                              key=f'demo-ack:{lead.pk}'))


def school_event(school, event, sentence, key=None):                          # P3
    return _told(send_to_many('P3', _platform_team(), {
        'event': event, 'event_sentence': sentence, 'details_line': f'{school.name}, {school.state or "no state"}',
        'school': school.name, 'school_type': school.school_type or 'not given', 'state': school.state or 'not given'},
        key_prefix=key or f'p3:{school.pk}:{event}'))


def term_dates_digest(recipients, summary):                                   # P4
    return _told(send_to_many('P4', recipients, {'summary': summary}, key_prefix=f'p4:{timezone.localdate()}'))


def platform_alert(what, detail=''):                                          # P5
    return _told(send_to_many('P5', _platform_team(), {'what': what, 'date': _today(), 'detail': detail or 'Please look.'},
                              key_prefix=f'p5:{what}:{timezone.localdate()}'))


def support_request(name, email, message):                                    # P6, P6T
    team = _told(send_to_many('P6T', _platform_team(), {'subject': message[:50], 'name': name, 'email': email, 'message': message},
                              key_prefix=f'support:{_h(email, message)}', reply_to=email))
    sender = _told(send_message('P6', email, {'first_name': (name or '').split(' ')[0]}, key=f'support-ack:{_h(email, message)}')) \
        if can_receive_email(email) else False
    return team or sender
