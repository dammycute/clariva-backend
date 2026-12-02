"""Every message the platform can send (plan 4.8), as data. The layout is in layout.py, so the wording
here is all that changes from one email to the next.

Each template says who gets it, whether it is essential (cannot be switched off) or optional, its
wording, the one button it has, and the values it needs. The ids are the plan's (A1, B3, F2 ...).
Never put a password, a child's marks, medical details, a full phone number or a secret key in one.
A text message (``sms``) is short, has no link that grants access, and goes only where the school or
the person has allowed it.
"""
import re
from dataclasses import dataclass, field
from string import Formatter

# Who gets it, in the footer line "You are getting this because ..."
WHY = {
    'owner': 'You are getting this because you are the owner of {school_name} on Clarriva.',
    'billing': 'You are getting this because you look after payments for {school_name} on Clarriva.',
    'staff': 'You are getting this because you have an account at {school_name} on Clarriva.',
    'account': 'You are getting this because of your account on Clarriva.',
    'family': 'You are getting this because your email address is on record for a student at {school_name}.',
    'enquirer': 'You are getting this because you asked about Clarriva.',
    'team': 'You are getting this because you are on the Clarriva team.',
}
# Platform mail has no school; its footer must not name one.
HELP = 'Need help? Reply to this email.'


@dataclass(frozen=True)
class Template:
    id: str
    title: str                     # for the preview page and the message log
    audience: str                  # 'school' (sent as "School name via Clarriva") or 'platform'
    why: str                       # a key of WHY
    category: str                  # account, billing, setup, school_life, fees, platform
    essential: bool
    priority: int                  # 1 launch, 2 soon, 3 later
    subject: str
    preview: str
    paragraphs: tuple
    details: tuple = ()
    button: tuple = ()             # (label, context key holding the link) or ()
    safety: bool = False
    sms: str = ''                  # the short text version, if it has one
    sample: dict = field(default_factory=dict, hash=False, compare=False)

    @property
    def needed(self):
        """The values a caller must give, read from every wording field."""
        texts = [self.subject, self.preview, *self.paragraphs, *(v for _, v in self.details), self.sms]
        names = {n for t in texts for _, n, _, _ in Formatter().parse(t) if n}
        if self.button:
            names.add(self.button[1])
        names |= {n for _, n, _, _ in Formatter().parse(WHY[self.why]) if n}
        return names


def T(id, title, audience, why, category, essential, priority, subject, preview, paragraphs, details=(), button=(),
      safety=False, sms='', sample=None):
    return Template(id, title, audience, why, category, essential, priority, subject, preview, tuple(paragraphs),
                    tuple(details), tuple(button), safety, sms, sample or {})


S = {'school_name': 'Queens College', 'first_name': 'Ada', 'portal_url': 'https://queens.clarriva.com',
     'link': 'https://queens.clarriva.com/example', 'minutes': 10, 'code': '482913', 'amount': '₦45,000',
     'term': '2nd Term', 'year': '2026/2027', 'reference': 'CLV-1042', 'date': '12 Jan 2027', 'days': 5}

CATALOG = {t.id: t for t in [
    # ---------------------------------------------------------------- account and security
    T('A1', 'Confirm your email (code)', 'platform', 'account', 'account', True, 1,
      'Your Clarriva code: {code}', 'Use this code to confirm your email address.',
      ['Use this code to confirm your email address. It works once and for {minutes} minutes.'],
      details=[('Your code', '{code}')], safety=True, sms='Your Clarriva code is {code}. It expires in {minutes} minutes. Do not share it.'),
    T('A2', 'Password reset (code)', 'platform', 'account', 'account', True, 1,
      'Your Clarriva password reset code: {code}', 'Use this code to choose a new password.',
      ['Someone asked to reset the password of your Clarriva account. Use this code to choose a new one. '
       'It works once and for {minutes} minutes.'],
      details=[('Your code', '{code}')], safety=True),
    T('A3', 'Your password was changed', 'platform', 'account', 'account', True, 1,
      'Your Clarriva password was changed', 'If this was not you, tell us now.',
      ['The password of your Clarriva account was changed on {date}.', 'You do not need to do anything if you did it.'],
      safety=True),
    T('A4', 'Your email or phone was changed', 'platform', 'account', 'account', True, 1,
      'Your {what} on Clarriva was changed', 'The {what} on your account changed.',
      ['The {what} on your Clarriva account was changed to {changed_to} on {date}.'],
      safety=True),
    T('A5', 'Someone reset your password', 'school', 'staff', 'account', True, 1,
      'Your password was reset by {by_name}', 'Your old password no longer works.',
      ['{by_name} reset your password at {school_name}. Your old password no longer works.',
       'Sign in with the new password you were given, then choose your own.'],
      button=('Sign in', 'link'), safety=True),
    T('A6', 'Staff invitation: set your password', 'school', 'staff', 'account', True, 1,
      'You are invited to {school_name} on Clarriva', 'Choose your password to start.',
      ['{invited_by} added you to {school_name} on Clarriva.',
       'Choose your own password to start. The link works once and for {days} days.'],
      details=[('Your sign-in email', '{email}')], button=('Set your password', 'link'), safety=True),
    T('A7', 'Invitation not used yet', 'school', 'staff', 'account', True, 2,
      'Your Clarriva invitation is still waiting', 'Choose your password to start.',
      ['You have not chosen your password for {school_name} yet. The link below works once and for {days} more days.'],
      button=('Set your password', 'link'), safety=True),
    T('A7S', 'Invitations not used (summary for the admin)', 'school', 'staff', 'account', True, 2,
      'Invitations still waiting at {school_name}', '{count} people have not set a password.',
      ['{count} people at {school_name} have not chosen their password yet: {names}.',
       'You can send each of them a new invitation from the Staff page.'],
      button=('Open the staff page', 'link')),
    T('A8', 'Your role or access changed', 'school', 'staff', 'account', True, 2,
      'Your role at {school_name} changed', 'Your access on Clarriva is now different.',
      ['Your role at {school_name} on Clarriva is now {role}.', 'This was changed by {by_name} on {date}.'],
      button=('Open Clarriva', 'link'), safety=True),
    T('A9', 'Your account was switched off or on', 'school', 'staff', 'account', True, 2,
      'Your Clarriva account was switched {switched}', 'Your access at {school_name} changed.',
      ['Your account at {school_name} on Clarriva was switched {switched} on {date}.'],
      safety=True),
    T('A10', 'New platform admin invitation', 'platform', 'account', 'account', True, 1,
      'You are invited to Clarriva as an admin', 'Choose your password to start.',
      ['{invited_by} made you an admin of the Clarriva platform.', 'Choose your own password to start. The link works once and for {days} days.'],
      details=[('Your sign-in email', '{email}')], button=('Set your password', 'link'), safety=True),
    T('A11', 'Many failed sign-ins', 'platform', 'account', 'account', True, 3,
      'Several failed sign-ins on your account', 'Someone may be guessing your password.',
      ['There were {count} failed sign-ins on your Clarriva account in the last hour.',
       'If it was you, you can ignore this. If not, choose a new password now.'],
      button=('Choose a new password', 'link'), safety=True),

    # ---------------------------------------------------------------- registration and subscription
    T('B1', 'Welcome', 'school', 'owner', 'billing', True, 1,
      'Welcome to Clarriva, {school_name}', 'Your school portal is ready.',
      ['Your school {school_name} is on Clarriva now. This is your school portal address:', '{portal_url}',
       'Setting up takes a few steps: the year and term, your classes, your staff and your students. '
       'The dashboard shows what to do next.'],
      button=('Open your dashboard', 'link')),
    T('B2', 'Registered but not paid', 'school', 'owner', 'billing', False, 2,
      '{school_name} is ready when you are', 'Pay for the term to open the whole school.',
      ['You set up {school_name} on Clarriva but have not paid for the term yet. You can keep setting up. '
       'Paying opens attendance, marks, fees and the rest.'],
      button=('See the price and pay', 'link')),
    T('B3', 'Payment received', 'school', 'billing', 'billing', True, 1,
      'Receipt: {amount} received for {term}', 'Thank you. Your payment is confirmed.',
      ['Thank you. Your payment for {school_name} is confirmed.'],
      details=[('Reference', '{reference}'), ('Amount', '{amount}'), ('Term', '{term} {year}'),
               ('Covers until', '{date}'), ('Student places', '{places}')],
      button=('See it on the Billing page', 'link')),
    T('B4', 'Payment failed or not confirmed', 'school', 'billing', 'billing', True, 1,
      'Your payment for {school_name} did not go through', 'No money was taken, or it is not confirmed yet.',
      ['We did not get a confirmed payment for {school_name} (reference {reference}).',
       'If money left your account, do not pay again yet. It can take a few minutes to confirm. Check the Billing page, '
       'or reply to this email with your reference.'],
      button=('Check the Billing page', 'link')),
    T('B5', 'Payment opens for next term', 'school', 'billing', 'billing', True, 2,
      'You can now pay for {term} at {school_name}', 'Payment for the next term is open.',
      ['Payment for {term} {year} is now open for {school_name}.'],
      button=('Pay for the term', 'link')),
    T('B6', 'New term soon: renew', 'school', 'billing', 'billing', True, 1,
      '{days} days until the new term: renew {school_name}', 'Pay so nothing stops for your students and staff.',
      ['The next term resumes in {days} days. Pay for it from the Billing page so nothing stops for your students and staff.'],
      button=('Open the Billing page', 'link')),
    T('B7', 'Term started: days left to pay', 'school', 'billing', 'billing', True, 1,
      'The new term has resumed: {school_name}', 'You have time to pay, and the portal stays open.',
      ['The new term has resumed. You have three weeks to pay for it, and the portal stays fully open until then.'],
      button=('Pay from the Billing page', 'link')),
    T('B8', 'Payment time ending soon', 'school', 'billing', 'billing', True, 1,
      '{days} days left to pay for {school_name}', 'After that, changes are blocked.',
      ['Your school\'s payment window closes in {days} days. After that, admins can still read and pay, but changes are blocked.'],
      button=('Pay from the Billing page', 'link')),
    T('B9', 'Access limited because unpaid', 'school', 'billing', 'billing', True, 1,
      '{school_name} is limited until the term is paid', 'Admins can still read and pay.',
      ['The payment window for {school_name} has closed. Admins can still read everything and pay, but changes are blocked until the term is paid.'],
      button=('Pay now', 'link')),
    T('B9R', 'Access opened again', 'school', 'billing', 'billing', True, 1,
      '{school_name} is open again', 'Thank you. Everything works again.',
      ['The term is paid, and {school_name} is fully open again.'],
      button=('Open your dashboard', 'link')),
    T('B10', 'Student places nearly full', 'school', 'billing', 'billing', True, 2,
      '{school_name}: {left} student places left', 'Add more cover before you run out.',
      ['Your plan covers {limit} students and {students} are enrolled, so {left} places are left. '
       'You can add more cover from the Billing page.'],
      button=('Add more cover', 'link')),
    T('B10F', 'Student places full', 'school', 'billing', 'billing', True, 2,
      '{school_name}: no student places left', 'New students cannot be added until you add cover.',
      ['Your plan covers {limit} students and all of them are used. New students cannot be added until you add more cover.'],
      button=('Add more cover', 'link')),
    T('B11', 'Cover changed by the platform team', 'school', 'billing', 'billing', True, 2,
      'The cover for {school_name} was changed', 'Your student places changed.',
      ['The Clarriva team changed the cover for {school_name}: {change}.'],
      details=[('Student places now', '{places}')], button=('See the Billing page', 'link')),
    T('B12', 'Refund or payment correction', 'school', 'billing', 'billing', True, 2,
      'A correction on your payment ({reference})', 'Your payment record was corrected.',
      ['Your payment {reference} for {school_name} was corrected: {change}.'],
      details=[('Amount', '{amount}'), ('Reference', '{reference}')], button=('See the Billing page', 'link')),
    T('B13', 'School suspended', 'school', 'owner', 'billing', True, 1,
      '{school_name} was suspended on Clarriva', 'Nobody can sign in until it is restored.',
      ['{school_name} was suspended on {date}. Nobody at the school can sign in until it is restored.', 'Reply to this email to find out why and what to do.'],
      safety=True),
    T('B13R', 'School restored', 'school', 'owner', 'billing', True, 1,
      '{school_name} is restored on Clarriva', 'Everyone can sign in again.',
      ['{school_name} was restored on {date}. Everyone can sign in again.'],
      button=('Open your dashboard', 'link')),

    # ---------------------------------------------------------------- setup and data
    T('D1', 'Setup not finished', 'school', 'owner', 'setup', False, 3,
      'Finish setting up {school_name}', '{done} of {total} setup steps are done.',
      ['{done} of {total} setup steps are done for {school_name}. The next one is: {next_step}.'],
      button=('Continue setting up', 'link')),
    T('D2', 'An import finished', 'school', 'staff', 'setup', True, 2,
      'Your import finished: {created} added', 'See what was added and what was not.',
      ['Your import into {school_name} {outcome}.'],
      details=[('Added', '{created}'), ('Not added', '{failed}')], button=('Open the import', 'link')),
    T('D3', 'A school backup was downloaded', 'school', 'owner', 'setup', True, 2,
      'A backup of {school_name} was downloaded', 'A full copy of your school records was taken.',
      ['{by_name} downloaded a full backup of {school_name} on {date}. It holds every record, so keep it safe.'],
      safety=True),

    # ---------------------------------------------------------------- school life (families and staff)
    T('E1', 'Report cards released', 'school', 'family', 'school_life', False, 2,
      'Report cards are ready at {school_name}', 'Sign in to view {term} {year}.',
      ['The {term} {year} report cards at {school_name} have been released. Sign in to the parent portal to view them.'],
      button=('Sign in to view', 'link'), sms='{school_name}: {term} report cards are ready. Sign in to the parent portal to view.'),
    T('E2', 'Announcement', 'school', 'family', 'school_life', False, 2,
      '{title}', 'A message from {school_name}.',
      ['{body}'], button=('Read it on the portal', 'link'), sms='{school_name}: {title}'),
    T('E3', 'Marks waiting for approval', 'school', 'staff', 'school_life', False, 2,
      '{count} sets of marks are waiting for you', 'Review and approve them.',
      ['{count} sets of marks at {school_name} are waiting for your approval.'],
      button=('Review the marks', 'link')),
    T('E4', 'Marks sent back or reopened', 'school', 'staff', 'school_life', False, 2,
      'Marks for {subject} were {action}', '{class_name}, {term}.',
      ['{by_name} {action} the {subject} marks for {class_name} ({term}).', 'Note: {note}'],
      button=('Open the marks', 'link')),
    T('E5', 'Exam results released', 'school', 'family', 'school_life', False, 3,
      'Results are out: {title}', 'Sign in to see them.',
      ['The results for {title} at {school_name} have been released. Sign in to the portal to see them.'],
      button=('Sign in to view', 'link'), sms='{school_name}: results for {title} are out. Sign in to see them.'),
    T('E6', 'Exam scheduled or changed', 'school', 'family', 'school_life', False, 3,
      'Exam {action}: {title}', '{date}',
      ['{title} at {school_name} has been {action}.'],
      details=[('When', '{date}'), ('Time allowed', '{minutes} minutes')], button=('See the exam', 'link'),
      sms='{school_name}: {title} {action} for {date}.'),
    T('E7', 'Repeated absence', 'school', 'family', 'school_life', False, 3,
      'A note about attendance at {school_name}', 'Please get in touch with the school.',
      ['{student_first_name} has been absent {days} school days in a row. Please get in touch with the school.'],
      sms='{school_name}: {student_first_name} has been absent {days} days in a row. Please contact the school.'),

    # ---------------------------------------------------------------- school fees (the school's money)
    T('F1', 'New fee bill', 'school', 'family', 'fees', False, 2,
      'A new fee bill from {school_name}', 'See what is due.',
      ['A new fee bill is ready for {student_first_name} at {school_name}.'],
      details=[('Fee', '{fee}'), ('Amount', '{amount}'), ('Due', '{date}')], button=('See the bill', 'link'),
      sms='{school_name}: a new fee of {amount} for {student_first_name} is due {date}.'),
    T('F2', 'Payment recorded', 'school', 'family', 'fees', True, 2,
      'Payment recorded: {amount}', 'Thank you. Your payment was recorded.',
      ['{school_name} recorded your payment for {student_first_name}.'],
      details=[('Amount', '{amount}'), ('Date', '{date}'), ('Balance', '{balance}')], button=('See the receipt', 'link'),
      sms='{school_name}: payment of {amount} recorded for {student_first_name}. Balance {balance}.'),
    T('F3', 'Payment reversed or corrected', 'school', 'family', 'fees', True, 2,
      'A payment was corrected: {amount}', 'Your fee record changed.',
      ['{school_name} corrected a payment for {student_first_name}: {change}.'],
      details=[('Amount', '{amount}'), ('Balance now', '{balance}')], button=('See the record', 'link'),
      sms='{school_name}: a payment of {amount} for {student_first_name} was corrected. Balance {balance}.'),
    T('F4', 'Fee reminder', 'school', 'family', 'fees', False, 3,
      'A fee reminder from {school_name}', 'A fee is due or overdue.',
      ['This is a reminder from {school_name} about fees for {student_first_name}.'],
      details=[('Balance', '{balance}'), ('Due', '{date}')], button=('See the bill', 'link'),
      sms='{school_name}: reminder, {balance} is due for {student_first_name} by {date}.'),

    # ---------------------------------------------------------------- platform team and sales
    T('P1', 'New demo request', 'platform', 'team', 'platform', True, 1,
      'Clarriva demo request: {school}', 'A school asked for a demo.',
      ['A new demo request came in.'],
      details=[('School', '{school}'), ('Name', '{name}'), ('Role', '{role}'), ('Phone', '{phone}'),
               ('Email', '{email}'), ('Students', '{students}'), ('Message', '{message}')]),
    T('P2', 'We received your demo request', 'platform', 'enquirer', 'platform', True, 3,
      'We got your Clarriva demo request', 'We will contact you soon.',
      ['Thank you for asking about Clarriva for {school}. We got your request and will contact you soon.'],
      ),
    T('P3', 'New school registered or paid', 'platform', 'team', 'platform', False, 2,
      '{event}: {school}', '{details_line}',
      ['{school} {event_sentence}.'], details=[('School', '{school}'), ('Type', '{school_type}'), ('State', '{state}')]),
    T('P4', 'Term dates missing or unconfirmed', 'platform', 'team', 'platform', True, 1,
      'Term dates need attention', 'Some states have missing or unconfirmed dates.',
      ['{summary}']),
    T('P5', 'Background jobs or sending failing', 'platform', 'team', 'platform', True, 2,
      'Clarriva: {what} is failing', 'Something needs a look.',
      ['{what} has been failing since {date}. {detail}']),
    T('P6', 'Support request received', 'platform', 'enquirer', 'platform', True, 3,
      'We got your message', 'We will reply soon.',
      ['Thank you for writing to Clarriva. We got your message and will reply soon.']),
    T('P6T', 'Support request for the team', 'platform', 'team', 'platform', True, 3,
      'Support request: {subject}', 'From {name}.',
      ['{name} wrote to support.'], details=[('From', '{email}'), ('Message', '{message}')]),
]}

# A few names that must never be values in a template.
FORBIDDEN_VALUES = {'password', 'passcode', 'pin', 'secret', 'api_key', 'marks', 'report_card', 'phone_number'}
