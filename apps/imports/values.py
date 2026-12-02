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


def split_name(text, order='first_last'):
    """(first, last) from one name. `order` says whether the surname comes first or last."""
    parts = clean_name(text).split(' ')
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


def parse_level_arm(text):
    """('JSS1', 'A') from 'js 1 a', 'Primary 3 Gold' is ('Primary 3', 'GOLD'). (None, None) if not understood."""
    raw = str(text or '').strip()
    key = class_key(raw)
    if not key:
        return None, None
    if key in STANDALONE:
        return STANDALONE[key], ''
    kg = re.fullmatch(r'(?:KG|KINDERGARTEN|KINDER)[12]?([A-Z]{0,2})', key)
    if kg:
        return 'Kindergarten', kg.group(1)
    m = re.fullmatch(r'([A-Z]+?)(\d{1,2})([A-Z]*)', key)
    if m:
        word, number, rest = m.groups()
        # "JSS1A": word JSS, number 1, arm A. A longer word may swallow letters: try every split.
        for cut in range(len(word), 0, -1):
            head = word[:cut]
            if head in LEVEL_WORDS:
                arm = word[cut:] + rest
                return f'{LEVEL_WORDS[head]}{"" if LEVEL_WORDS[head] in ("JSS", "SS") else " "}{int(number)}', arm
        return None, None
    # "PRIMARY GOLD" or "JSS A" with no number
    return None, None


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
        level_name, arm = parse_level_arm(raw)
        if not level_name:
            return ClassMatch('unclear', raw, reason=f'"{raw}" does not look like one of your classes. '
                              'Write it like JSS1A or Primary 3B, or pick a class.')
        level = self.levels.get(level_name.lower())
        if level is None:
            return ClassMatch('unclear', raw, reason=f'"{level_name}" is not one of your levels. '
                              'Turn it on in Settings, or pick a class.')
        arm = (arm or '').upper()
        label = arm if len(arm) <= 2 else f' {arm.title()}'
        canonical = f'{level.name}{label}'
        hit = self.by_key.get(class_key(canonical))
        if hit is not None:
            return ClassMatch('found', raw, klass=hit)
        if not arm:
            in_level = [c for c in self.classes if (c.year_group or '').lower() == level.name.lower()]
            if len(in_level) == 1:
                return ClassMatch('found', raw, klass=in_level[0])
            if len(in_level) > 1:
                return ClassMatch('unclear', raw, reason=f'{level.name} has several classes '
                                  f'({", ".join(c.name for c in in_level[:4])}). Say which one.',
                                  options=[c.name for c in in_level])
        if not level.is_active:
            return ClassMatch('unclear', raw, reason=f'{level.name} is switched off. Switch it on in Settings first.')
        return ClassMatch('missing', raw, name=canonical, year_group=level.name, arm=arm)
