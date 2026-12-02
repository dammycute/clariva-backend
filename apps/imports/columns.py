"""Guess which column of a school's own spreadsheet is which field.

Schools write their headings in many ways ("Surname", "SURNAME:", "Pupil's name", "Sex", "Parent's
phone no."). We guess from the heading and from what is in the column, and the person confirms
each guess on screen. Nothing here decides alone: a wrong guess can always be changed.
"""
import re

STUDENT_FIELDS = {
    'full_name': {'label': 'Full name (one column)', 'help': 'First and last name together, such as "Ada Obi".'},
    'first_name': {'label': 'First name', 'help': 'The given name.'},
    'last_name': {'label': 'Surname', 'help': 'The family name.'},
    'other_names': {'label': 'Other names', 'help': 'Middle names; added after the first name.'},
    'gender': {'label': 'Gender', 'help': 'M, F, Male, Female, Boy or Girl.'},
    'class': {'label': 'Class (with arm)', 'help': 'Such as JSS1A, JSS 1 A, SS2-B or Primary 3 Gold.'},
    'level': {'label': 'Level only', 'help': 'Such as JSS1 or Primary 3. Use with an Arm column.'},
    'arm': {'label': 'Arm only', 'help': 'Such as A, B or Gold. Use with a Level column.'},
    'admission_no': {'label': 'Admission number', 'help': 'Your own number. Leave out to have numbers made for you.'},
    'date_of_birth': {'label': 'Date of birth', 'help': 'Any usual way of writing it.'},
    'guardian_name': {'label': 'Parent or guardian name', 'help': 'Who we contact.'},
    'guardian_phone': {'label': 'Parent or guardian phone', 'help': 'Used to find brothers and sisters.'},
    'guardian_email': {'label': 'Parent or guardian email', 'help': 'Only if it is a real email address.'},
}

STAFF_FIELDS = {
    'full_name': {'label': 'Full name (one column)', 'help': 'First and last name together.'},
    'first_name': {'label': 'First name', 'help': 'The given name.'},
    'last_name': {'label': 'Surname', 'help': 'The family name.'},
    'email': {'label': 'Email', 'help': 'Needed. It is the staff member\'s sign-in.'},
    'phone': {'label': 'Phone', 'help': 'Optional.'},
    'role': {'label': 'Job title', 'help': 'Teacher, Principal, Bursar ... Empty means Teacher.'},
    'qualification': {'label': 'Qualification', 'help': 'Optional.'},
    'subjects': {'label': 'Subjects taught', 'help': 'Separate with commas. Matched to your subjects.'},
    'classes': {'label': 'Classes taught', 'help': 'Separate with commas, such as JSS1A, JSS1B.'},
    'date_joined': {'label': 'Date joined', 'help': 'Optional.'},
}

SYNONYMS = {
    'students': {
        'full_name': ['name', 'names', 'full name', 'fullname', 'student name', 'pupil name', 'name of student',
                      'name of pupil', 'student', 'pupil', 'pupils name', 'students name', 'candidate name'],
        'first_name': ['first name', 'firstname', 'given name', 'forename', 'first', 'christian name'],
        'last_name': ['surname', 'last name', 'lastname', 'family name', 'sur name', 'last'],
        'other_names': ['other names', 'other name', 'middle name', 'middlename', 'othernames', 'middle names'],
        'gender': ['gender', 'sex', 'm f', 'male female'],
        'class': ['class', 'class name', 'classroom', 'current class', 'class arm', 'class and arm', 'form',
                  'class grade', 'grade'],
        'level': ['level', 'year', 'year group', 'class level', 'grade level', 'yr', 'year of study'],
        'arm': ['arm', 'section', 'stream', 'division', 'class arm only', 'house'],
        'admission_no': ['admission no', 'admission number', 'adm no', 'adm number', 'admission', 'reg no',
                         'registration number', 'registration no', 'student id', 'pupil no', 'student number',
                         'admission num', 'adm', 'reg number', 'id number', 'student no'],
        'date_of_birth': ['dob', 'date of birth', 'birth date', 'birthday', 'birth', 'd o b', 'born'],
        'guardian_name': ['parent', 'parent name', 'guardian', 'guardian name', 'parents name', 'parent guardian',
                          'father', 'mother', 'fathers name', 'mothers name', 'name of parent', 'next of kin',
                          'parent or guardian', 'parent guardian name'],
        'guardian_phone': ['phone', 'parent phone', 'guardian phone', 'phone number', 'mobile', 'parent number',
                           'contact', 'guardian number', 'parent contact', 'telephone', 'whatsapp', 'tel',
                           'parent phone number', 'phone no', 'mobile number', 'contact number', 'parent mobile',
                           'guardian phone number', 'parent s phone', 'parents phone'],
        'guardian_email': ['email', 'parent email', 'guardian email', 'e mail', 'email address', 'parents email'],
    },
    'staff': {
        'full_name': ['name', 'full name', 'fullname', 'staff name', 'teacher', 'teachers name', 'names'],
        'first_name': ['first name', 'firstname', 'given name', 'forename'],
        'last_name': ['surname', 'last name', 'lastname', 'family name'],
        'email': ['email', 'email address', 'e mail', 'mail'],
        'phone': ['phone', 'phone number', 'mobile', 'telephone', 'tel', 'contact', 'whatsapp', 'mobile number'],
        'role': ['role', 'job title', 'title', 'designation', 'position', 'job', 'post', 'rank'],
        'qualification': ['qualification', 'qualifications', 'degree', 'education'],
        'subjects': ['subjects', 'subject', 'subjects taught', 'teaches', 'subject taught', 'courses'],
        'classes': ['classes', 'class', 'classes taught', 'class taught', 'assigned classes', 'arms'],
        'date_joined': ['date joined', 'date of employment', 'joined', 'start date', 'employed', 'date employed',
                        'date of joining', 'date of appointment'],
    },
}

ROW_NUMBER_HEADINGS = {'s n', 'sn', 's no', 'sno', 'no', 'number', 'serial', 'serial number', 'sr', 'sr no',
                       'index', 'item', 'n'}
NAME_SOURCES = {'students': 'full_name', 'staff': 'full_name'}

PHONE = re.compile(r'^\+?[\d\s\-()]{9,16}$')
DATEISH = re.compile(r'^\d{1,4}[/\-. ]\d{1,2}[/\-. ]\d{1,4}$|^\d{4}-\d{2}-\d{2}')


def norm(text):
    """A heading in plain lowercase words: "Parent's Phone No." -> "parent s phone no"."""
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(text or '').lower()).split())


def fields_for(kind):
    return STUDENT_FIELDS if kind == 'students' else STAFF_FIELDS


def _content_hint(kind, samples):
    """What a column of unlabelled values looks like, or None."""
    values = [v for v in samples if v]
    if len(values) < 2:
        return None
    lowered = {v.lower() for v in values}
    if kind == 'students' and lowered <= {'m', 'f', 'male', 'female', 'boy', 'girl', 'b', 'g'}:
        return 'gender'
    if all('@' in v and '.' in v for v in values):
        return 'guardian_email' if kind == 'students' else 'email'
    if all(PHONE.match(v) for v in values):
        return 'guardian_phone' if kind == 'students' else 'phone'
    if all(DATEISH.match(v) for v in values):
        return 'date_of_birth' if kind == 'students' else 'date_joined'
    return None


def guess_header_row(rows, kind):
    """The row that holds the headings: school lists often have a title or the school's name above."""
    vocabulary = {norm(w) for words in SYNONYMS[kind].values() for w in words}
    best, best_score = 0, -1
    for index, row in enumerate(rows[:15]):
        cells = [norm(c) for c in row if str(c).strip()]
        if len(cells) < 2:
            continue
        hits = sum(1 for c in cells if c in vocabulary or any(c.startswith(v + ' ') or c.endswith(' ' + v)
                                                               for v in vocabulary if len(v) > 3))
        numeric = sum(1 for c in cells if c.replace(' ', '').isdigit())
        score = hits * 3 + len(cells) - numeric * 2
        if score > best_score:
            best, best_score = index, score
    return best


def guess_mapping(kind, headers, columns, remembered=None):
    """For each column: ``{'index', 'heading', 'field', 'sure', 'why', 'samples'}``.

    `remembered` is ``{normalised heading: field or None}`` from this school's earlier imports.
    A field is given to at most one column; the first sure match wins.
    """
    synonyms = SYNONYMS[kind]
    remembered = remembered or {}
    out, taken = [], set()
    for index, heading in enumerate(headers):
        samples = [r[index] for r in columns if index < len(r)][:5]
        key = norm(heading)
        field, sure, why = None, False, ''
        if not key and not any(samples):
            out.append({'index': index, 'heading': heading, 'field': None, 'sure': True,
                        'why': 'Empty column', 'samples': samples})
            continue
        if key in remembered and (remembered[key] is None or remembered[key] not in taken):
            field, sure, why = remembered[key], True, 'Same as your last import'
        elif key in ROW_NUMBER_HEADINGS:
            field, sure, why = None, True, 'Looks like a row number'
        else:
            exact = [f for f, words in synonyms.items() if key in {norm(w) for w in words}]
            if exact:
                field, sure, why = exact[0], True, 'The heading matches'
            else:
                # "Parent's phone no." etc: every word of a known heading appears in this one
                words = set(key.split())
                loose = [(f, w) for f, ws in synonyms.items() for w in ws
                         if len(norm(w)) > 3 and set(norm(w).split()) <= words]
                if loose:
                    field = max(loose, key=lambda fw: len(fw[1]))[0]
                    sure, why = False, 'The heading looks like this'
                else:
                    hint = _content_hint(kind, samples)
                    if hint:
                        field, sure, why = hint, False, 'The values look like this'
        if field in taken:
            field, sure, why = None, False, 'Another column was already matched to this'
        if field:
            taken.add(field)
        out.append({'index': index, 'heading': heading, 'field': field, 'sure': sure,
                    'why': why, 'samples': samples})
    return out


def missing_for(kind, mapping):
    """What the mapping still needs, as plain sentences. Empty means it is enough to go on."""
    chosen = {f for f in mapping.values() if f}
    problems = []
    if not ({'full_name'} <= chosen or ('first_name' in chosen and 'last_name' in chosen)
            or ('last_name' in chosen and 'other_names' in chosen)):
        problems.append('Say which column holds the name: one Full name column, or a First name and a Surname.')
    if kind == 'staff' and 'email' not in chosen:
        problems.append('Staff need an email address. Say which column holds it.')
    return problems


def describe_fields(kind):
    """What the tool understands, for the on-screen instructions: each field, what it means, the
    headings it also recognises, and whether it is needed."""
    out = []
    for key, info in fields_for(kind).items():
        also = [w.title() for w in SYNONYMS[kind].get(key, [])][:6]
        out.append({'key': key, **info, 'also_called': also})
    return out
