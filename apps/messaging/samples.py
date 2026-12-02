"""Made-up values for every template, for the preview command and the tests. Nothing here is real."""
from .catalog import CATALOG

SAMPLE = {
    'school_name': 'Queens College', 'first_name': 'Ada', 'portal_url': 'https://queens.clarriva.com',
    'link': 'https://queens.clarriva.com/dashboard', 'minutes': '10', 'code': '482913', 'amount': '₦45,000',
    'term': '2nd Term', 'year': '2026/2027', 'reference': 'CLV-1042', 'date': '12 Jan 2027', 'days': '5',
    'what': 'sending email', 'changed_to': 'a***@gmail.com', 'by_name': 'Mrs Obi', 'invited_by': 'Mrs Obi',
    'email': 'ada@queens.test', 'count': '3', 'names': 'Bayo Eze, Chi Ola', 'role': 'Teacher', 'switched': 'off',
    'places': '110', 'left': '6', 'limit': '110', 'students': '104', 'change': 'two extra places were added',
    'done': '4', 'total': '10', 'next_step': 'Create your classes', 'outcome': 'finished', 'created': '120',
    'failed': '2', 'title': 'Mid-term break begins on Friday', 'body': 'School closes at 12 noon on Friday for the break.',
    'subject': 'Mathematics', 'action': 'sent back', 'class_name': 'JSS1A', 'note': 'The exam mark looks wrong',
    'student_first_name': 'Chi', 'fee': 'Tuition', 'balance': '₦5,000', 'school': 'Queens College', 'name': 'Bayo Eze',
    'phone': '0803 *** 4567', 'message': 'We would like a demo for next term.', 'event': 'New school',
    'event_sentence': 'registered on Clarriva', 'details_line': 'A school just registered.', 'school_type': 'Secondary',
    'state': 'Oyo', 'summary': 'Three states have no dates for 2027.', 'detail': 'The last good run was yesterday.',
}


def sample_for(template_id):
    """The made-up values one template needs (and a few spare ones, which are ignored)."""
    template = CATALOG[template_id]
    ctx = {k: SAMPLE[k] for k in template.needed if k in SAMPLE}
    ctx.setdefault('first_name', SAMPLE['first_name'])
    return ctx
