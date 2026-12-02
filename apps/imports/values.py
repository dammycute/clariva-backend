"""Turn the many ways a school writes a value into one clean value, or say it is unclear.

Nothing here guesses silently where a wrong guess would hurt: an unclear date is asked about, a
class that cannot be told apart is reported, and nothing is ever taken from a name alone.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from django.core.exceptions import ValidationError
from django.core.validators import validate_email


# ------------------------------------------------------------------ names

def clean_name(text):
    """Collapse spaces; an ALL CAPS or all lowercase name becomes Title Case."""
    text = ' '.join(str(text or '').split())
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 3 and (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
        text = re.sub(r"[A-Za-z]+('[A-Za-z]+)?", lambda m: "'".join(p.capitalize() for p in m.group(0).split("'")), text)
    # "OBI Ada": a surname written in capitals on its own
    words = [w.capitalize() if len(w) >= 3 and w.isalpha() and w.isupper() else w for w in text.split(' ')]
    return ' '.join(words)


TITLES = {'mr', 'mrs', 'miss', 'ms', 'mx', 'dr', 'prof', 'professor', 'engr', 'engineer', 'chief', 'alh', 'alhaji',
          'alhaja', 'hajia', 'haj', 'mal', 'mallam', 'malam', 'pastor', 'rev', 'reverend', 'barr', 'barrister', 'sir',
          'madam', 'evang', 'evangelist', 'elder', 'deacon', 'deaconess', 'hon', 'sen', 'arc', 'arch', 'pst', 'apostle',
          'imam', 'sheikh', 'oba', 'high', 'lady', 'dame', 'otunba', 'chief', 'dcn', 'comrade'}


def strip_titles(text):
    """'Dr. Mrs. Funke Oladipo' -> 'Funke Oladipo'. A name that is only a title is left as it is."""
    words = str(text or '').split()
    while len(words) > 1 and re.sub(r'[^a-z]', '', words[0].lower()) in TITLES:
        words.pop(0)
    return ' '.join(words)


def split_name(text, order='first_last'):
    """(first, last) from one name, without titles such as Mr or Dr. `order` says whether the surname
    comes first or last."""
    parts = clean_name(strip_titles(text)).split(' ')
    parts = [p for p in parts if p]
    if not parts:
        return '', ''
    if len(parts) == 1:
        return parts[0], ''
    if order == 'last_first':
        return ' '.join(parts[1:]), parts[0]
    return parts[0], ' '.join(parts[1:])


# ------------------------------------------------------------------ simple values

def clean_gender(text):
    """'Male', 'Female', '' for blank, or None when it is not understood."""
    value = re.sub(r'[^a-z]', '', str(text or '').lower())
    if not value:
        return ''
    if value in ('m', 'male', 'boy', 'b', 'man'):
        return 'Male'
    if value in ('f', 'female', 'girl', 'g', 'woman'):
        return 'Female'
    return None


def clean_phone(text):
    """(number, warning). A Nigerian mobile number is written 0 followed by ten digits; Excel often
    drops the 0 or a school writes +234. Anything else is kept as typed, with a warning."""
    raw = str(text or '').strip()
    if not raw:
        return '', ''
    several = [p for p in re.split(r'\s*(?:/|;|,|\bor\b|\band\b|&)\s*', raw, flags=re.I) if p.strip()]
    if len(several) > 1:
        first, warning = clean_phone(several[0])
        extra = 'Only the first of several numbers is kept.'
        return first, (warning + ' ' + extra).strip() if warning else extra
    digits = re.sub(r'\D', '', raw)
    if digits.startswith('234') and len(digits) == 13:
        digits = '0' + digits[3:]
    elif len(digits) == 10 and digits[0] in '789':
        digits = '0' + digits
    if len(digits) == 11 and digits.startswith('0'):
        return digits, ''
    return raw[:20], f'"{raw}" does not look like a Nigerian phone number. Check it.'


def clean_email(text):
    """(email, problem). An empty value is fine."""
    value = str(text or '').strip().lower()
    if not value:
        return '', ''
    try:
        validate_email(value)
    except ValidationError:
        return '', f'"{value}" is not an email address.'
    return value, ''


STATUSES = {
    'active': 'active', 'current': 'active', 'enrolled': 'active', 'continuing': 'active', 'present': 'active',
    'suspended': 'suspended', 'suspension': 'suspended',
    'inactive': 'inactive', 'dormant': 'inactive',
    'graduated': 'graduated', 'alumni': 'graduated', 'alumnus': 'graduated', 'completed': 'graduated',
    'transferred': 'transferred', 'transfer': 'transferred',
    'withdrawn': 'withdrawn', 'left': 'withdrawn', 'dropped': 'withdrawn', 'expelled': 'withdrawn',
}


def clean_status(text):
    """'active', 'suspended' ... or None when it is not understood. Blank means active."""
    value = re.sub(r'[^a-z]', '', str(text or '').lower())
    if not value:
        return 'active'
    return STATUSES.get(value)


# ------------------------------------------------------------------ dates

_NUMERIC = re.compile(r'^(\d{1,4})[/\-. ](\d{1,2})[/\-. ](\d{1,4})$')
_WORDS = ('%d %B %Y', '%d %b %Y', '%B %d %Y', '%b %d %Y', '%d-%b-%Y', '%d-%B-%Y', '%d %B, %Y', '%B %d, %Y',
          '%b %d, %Y')


def _valid(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def date_is_ambiguous(text):
    """True for a date like 03/04/2015 whose day and month could be either way round."""
    m = _NUMERIC.match(str(text or '').strip())
    if not m:
        return False
    a, b, c = m.groups()
    if len(a) == 4:
        return False                                   # year first: 2015-03-04
    return int(a) <= 12 and int(b) <= 12 and a != b


def parse_date(text, order='dmy'):
    """(date or None, problem). `order` is 'dmy' or 'mdy' for numbers like 03/04/2015."""
    raw = str(text or '').strip()
    if not raw:
        return None, ''
    m = _NUMERIC.match(raw)
    if m:
        a, b, c = m.groups()
        if len(a) == 4:
            parsed = _valid(int(a), int(b), int(c))
        else:
            year = int(c) + (2000 if len(c) == 2 and int(c) < 40 else 1900 if len(c) == 2 else 0)
            first, second = int(a), int(b)
            if first > 12:
                day, month = first, second
            elif second > 12:
                day, month = second, first
            else:
                day, month = (first, second) if order == 'dmy' else (second, first)
            parsed = _valid(year, month, day)
        return (parsed, '') if parsed else (None, f'"{raw}" is not a real date.')
    cleaned = raw.replace(',', ', ').replace('  ', ' ')
    for pattern in _WORDS:
        try:
            return datetime.strptime(cleaned, pattern).date(), ''
        except ValueError:
            continue
    return None, f'"{raw}" could not be read as a date.'


# ------------------------------------------------------------------ classes

LEVEL_WORDS = {
    'JS': 'JSS', 'JSS': 'JSS', 'JUNIOR': 'JSS', 'JUNIORSECONDARY': 'JSS', 'JSSS': 'JSS',
    'SS': 'SS', 'SSS': 'SS', 'SENIOR': 'SS', 'SENIORSECONDARY': 'SS',
    'P': 'Primary', 'PRI': 'Primary', 'PRIM': 'Primary', 'PRIMARY': 'Primary', 'BASIC': 'Primary', 'BS': 'Primary',
    'N': 'Nursery', 'NUR': 'Nursery', 'NURS': 'Nursery', 'NURSERY': 'Nursery',
}
STANDALONE = {'KG': 'Kindergarten', 'K': 'Kindergarten', 'KINDER': 'Kindergarten', 'KINDERGARTEN': 'Kindergarten',
              'CRECHE': 'Creche', 'DAYCARE': 'Creche', 'PREKG': 'Creche', 'PRENURSERY': 'Creche',
              'REC': 'Creche', 'RECEPTION': 'Creche'}


def class_key(text):
    return re.sub(r'[^A-Z0-9]', '', str(text or '').upper())


def _arm_label(rest):
    """The arm as a school writes it: 'a' -> 'A', 'science a' -> 'Science A', 'GOLD' -> 'Gold'."""
    words = [w for w in re.split(r'[\s.\-_/,]+', str(rest or '').strip()) if w]
    return ' '.join(w.upper() if len(w) <= 2 else w.capitalize() for w in words)


def year_alias(number):
    """Year 1-6 are Primary 1-6, Year 7-9 are JSS1-3, Year 10-12 are SS1-3 (the usual British-style naming)."""
    if 1 <= number <= 6:
        return f'Primary {number}'
    if 7 <= number <= 9:
        return f'JSS{number - 6}'
    if 10 <= number <= 12:
        return f'SS{number - 9}'
    return None


def parse_level_arm_ex(text):
    """(level, arm, note). `note` is set when the level was worked out from another naming, such as
    Year 7 for JSS1, so the person can see the assumption. (None, None, '') if not understood."""
    raw = str(text or '').strip()
    key = class_key(raw)
    if not key:
        return None, None, ''
    if key in STANDALONE:
        return STANDALONE[key], '', ''
    kg = re.fullmatch(r'(?:KG|KINDERGARTEN|KINDER)[12]?([A-Z]{0,2})', key)
    if kg:
        return 'Kindergarten', kg.group(1), ''
    m = re.match(r'^\s*([A-Za-z]+)[\s.\-_/]*(\d{1,2})[\s.\-_/]*(.*)$', raw)
    if not m:
        return None, None, ''
    word, number, rest = m.group(1).upper(), int(m.group(2)), m.group(3)
    if word in ('YEAR', 'YR', 'YRS'):
        name = year_alias(number)
        if name is None:
            return None, None, ''
        return name, _arm_label(rest), f'"Year {number}" is taken as {name}.'
    if word in LEVEL_WORDS:
        level = LEVEL_WORDS[word]
        return f'{level}{"" if level in ("JSS", "SS") else " "}{number}', _arm_label(rest), ''
    return None, None, ''


def parse_level_arm(text):
    """('JSS1', 'A') from 'js 1 a'. (None, None) if not understood."""
    level, arm, _ = parse_level_arm_ex(text)
    return level, arm


@dataclass
class ClassMatch:
    """What a typed class turned out to be."""
    state: str                                   # 'found' | 'missing' | 'unclear' | 'blank'
    raw: str = ''
    klass: object = None
    name: str = ''                               # the class name to create when missing
    year_group: str = ''
    arm: str = ''
    reason: str = ''
    note: str = ''                               # an assumption the person should see, such as Year 7 = JSS1
    options: list = field(default_factory=list)


class ClassResolver:
    """Match what a school typed against its own classes and levels."""

    def __init__(self, classes, levels):
        self.classes = list(classes)
        self.levels = {l.name.lower(): l for l in levels}
        self.by_key = {class_key(c.name): c for c in self.classes}

    def resolve(self, text):
        raw = ' '.join(str(text or '').split())
        if not raw:
            return ClassMatch('blank', raw)
        hit = self.by_key.get(class_key(raw))
        if hit is not None:
            return ClassMatch('found', raw, klass=hit)
        level_name, arm, note = parse_level_arm_ex(raw)
        literal = re.match(r'^\s*([A-Za-z]+)[\s.\-_/]*(\d{1,2})[\s.\-_/]*(.*)$', raw)
        if literal and f'{literal.group(1)} {int(literal.group(2))}'.lower() in self.levels:
            # the school has a level written exactly this way (it renamed JSS1 to "Year 7"): use it
            level_name = f'{literal.group(1)} {int(literal.group(2))}'
            arm, note = _arm_label(literal.group(3)), ''
        if not level_name:
            return ClassMatch('unclear', raw, reason=f'"{raw}" does not look like one of your classes. '
                              'Write it like JSS1A or Primary 3B, or pick a class.')
        level = self.levels.get(level_name.lower())
        if level is None:
            return ClassMatch('unclear', raw, reason=f'"{level_name}" is not one of your levels. '
                              'Turn it on in Settings, or pick a class.')
        arm = (arm or '').strip()
        canonical = f'{level.name}{arm}' if len(arm) <= 2 else f'{level.name} {arm}'
        hit = self.by_key.get(class_key(canonical))
        if hit is not None:
            return ClassMatch('found', raw, klass=hit, note=note)
        if not arm:
            in_level = [c for c in self.classes if (c.year_group or '').lower() == level.name.lower()]
            if len(in_level) == 1:
                return ClassMatch('found', raw, klass=in_level[0], note=note)
            if len(in_level) > 1:
                return ClassMatch('unclear', raw, reason=f'{level.name} has several classes '
                                  f'({", ".join(c.name for c in in_level[:4])}). Say which one.',
                                  options=[c.name for c in in_level])
        if not level.is_active:
            return ClassMatch('unclear', raw, reason=f'{level.name} is switched off. Switch it on in Settings first.')
        return ClassMatch('missing', raw, name=canonical, year_group=level.name, arm=arm[:10], reason=note)
