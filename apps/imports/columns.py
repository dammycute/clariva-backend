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
    'status': {'label': 'Student status', 'help': 'Active, Suspended, Inactive, Graduated, Transferred or Withdrawn. Empty means Active.'},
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
        'full_name': ['name', 'names', 'full name', 'fullname', 'student name', 'pupil name', 'name of student', 'student full name',
                      'pupil full name', 'full names',
                      'name of pupil', 'student', 'pupil', 'pupils name', 'students name', 'candidate name'],
        'first_name': ['first name', 'firstname', 'given name', 'forename', 'first', 'christian name', 'given names'],
        'last_name': ['surname', 'last name', 'lastname', 'family name', 'sur name', 'last'],
        'other_names': ['other names', 'other name', 'middle name', 'middlename', 'othernames', 'middle names'],
        'gender': ['gender', 'sex', 'm f', 'male female', 'pupil gender', 'student gender', 'pupil sex', 'student sex'],
        'class': ['class', 'class name', 'classroom', 'current class', 'class arm', 'class and arm', 'form',
                  'class grade', 'grade', 'form class', 'class form', 'year class', 'class year', 'current form'],
        'level': ['level', 'year', 'year group', 'class level', 'grade level', 'yr', 'year of study', 'level of study'],
        'arm': ['arm', 'section', 'stream', 'division', 'class arm only', 'house'],
        'admission_no': ['admission no', 'admission number', 'adm no', 'adm number', 'admission', 'reg no', 'matric id',
                         'matric no', 'matric number', 'matric', 'file ref', 'file reference', 'file no', 'file number',
                         'reference', 'ref', 'ref no', 'student ref', 'pupil id',
                         'registration number', 'registration no', 'student id', 'pupil no', 'student number',
                         'admission num', 'adm', 'reg number', 'id number', 'student no'],
        'date_of_birth': ['dob', 'date of birth', 'birth date', 'birthday', 'birth', 'd o b', 'born'],
        'guardian_name': ['parent', 'parent name', 'guardian', 'guardian name', 'parents name', 'parent guardian', 'sponsor',
                          'sponsor name', 'primary contact', 'primary contact name', 'primary contact mother guardian',
                          'primary guardian', 'main contact', 'contact name', 'contact person', 'parent contact name',
                          'father', 'mother', 'fathers name', 'mothers name', 'name of parent', 'next of kin',
                          'parent or guardian', 'parent guardian name'],
        'guardian_phone': ['phone', 'parent phone', 'guardian phone', 'phone number', 'mobile', 'parent number', 'sponsor mobile',
                           'sponsor phone', 'sponsor number', 'primary phone', 'primary mobile', 'primary number',
                           'parent phone no', 'parent mobile number', 'guardian mobile',
                           'contact', 'guardian number', 'parent contact', 'telephone', 'whatsapp', 'tel',
                           'parent phone number', 'phone no', 'mobile number', 'contact number', 'parent mobile',
                           'guardian phone number', 'parent s phone', 'parents phone'],
        'guardian_email': ['email', 'parent email', 'guardian email', 'e mail', 'email address', 'parents email',
                           'sponsor email', 'sponsor e mail', 'primary email', 'parent email address',
                           'guardian email address', 'parent e mail'],
        'status': ['status', 'student status', 'pupil status', 'enrolment status', 'enrollment status'],
    },
    'staff': {
        'full_name': ['name', 'full name', 'fullname', 'staff name', 'teacher', 'teachers name', 'names', 'staff full name',
                      'name of staff', 'name of teacher', 'employee name', 'full names'],
        'first_name': ['first name', 'firstname', 'given name', 'forename'],
        'last_name': ['surname', 'last name', 'lastname', 'family name'],
        'email': ['email', 'email address', 'e mail', 'mail', 'official email', 'work email', 'school email', 'staff email'],
        'phone': ['phone', 'phone number', 'mobile', 'telephone', 'tel', 'contact', 'whatsapp', 'mobile number',
                  'official phone', 'phone no'],
        'role': ['role', 'job title', 'title', 'designation', 'position', 'job', 'post', 'rank', 'designation role',
                 'designation and role', 'role designation', 'staff role', 'job role'],
        'qualification': ['qualification', 'qualifications', 'degree', 'education', 'academic qualification',
                          'academic qualifications'],
        'subjects': ['subjects', 'subject', 'subjects taught', 'teaches', 'subject taught', 'courses', 'teaching subjects',
                     'teaching subject', 'subjects handled'],
        'classes': ['classes', 'class', 'classes taught', 'class taught', 'assigned classes', 'arms'],
        'date_joined': ['date joined', 'date of employment', 'employment date', 'date employed', 'joined', 'start date', 'employed', 'date employed',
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


# Single words that are safe to match inside a longer heading ("Pupil Gender" is a gender). Words such
# as "name", "student", "contact" or "status" are not: "Student Type" is not a name, "Tuition Status" is
# not the student's status, "Secondary Contact" is not a phone number.
SAFE_WORDS = {'email', 'phone', 'mobile', 'gender', 'sex', 'surname', 'class', 'level', 'arm', 'dob', 'subjects',
              'subject', 'qualification', 'qualifications', 'role', 'designation', 'telephone', 'whatsapp'}
NO_LOOSE = {'status', 'full_name'}              # only the exact headings count for these
STOP_HINTS = ('tuition', 'fee', 'payment', 'balance', 'address', 'house', 'blood', 'religion', 'tribe', 'nationality',
              'secondary', 'second', 'alternate', 'emergency', 'type', 'trcn')


def _fits(field, samples):
    """Do the values in the column look like what this field holds?"""
    values = [v for v in samples if v]
    if len(values) < 2 or field not in ('guardian_phone', 'phone', 'guardian_email', 'email', 'date_of_birth',
                                         'date_joined', 'gender'):
        return True
    if field in ('guardian_phone', 'phone'):
        ok = lambda v: bool(PHONE.match(v.split('/')[0].split(',')[0].strip()))
    elif field in ('guardian_email', 'email'):
        ok = lambda v: '@' in v
    elif field == 'gender':
        ok = lambda v: v.lower() in {'m', 'f', 'male', 'female', 'boy', 'girl', 'b', 'g'}
    else:
        ok = lambda v: bool(DATEISH.match(v)) or bool(re.search(r'\d{4}', v))
    return sum(1 for v in values if ok(v)) * 2 >= len(values)


def guess_mapping(kind, headings, columns, remembered=None):
    """For each column: ``{'index', 'heading', 'field', 'sure', 'why', 'samples'}``.

    `remembered` is ``{normalised heading: field or None}`` from this school's earlier imports.
    A field goes to at most one column. Exact headings are settled first, then looser ones, then what
    the values look like, so a vague heading cannot take a field from a clear one.
    """
    synonyms = SYNONYMS[kind]
    remembered = remembered or {}
    exact_words = {f: {norm(w) for w in ws} for f, ws in synonyms.items()}
    guesses = [None] * len(headings)
    taken = set()

    def give(i, field, sure, why):
        guesses[i] = {'field': field, 'sure': sure, 'why': why}
        if field:
            taken.add(field)

    samples_of = [[r[i] for r in columns if i < len(r)][:5] for i in range(len(headings))]
    keys = [norm(h) for h in headings]

    # 1. what this school chose last time, and clearly named columns
    for i, key in enumerate(keys):
        if not key and not any(samples_of[i]):
            give(i, None, True, 'Empty column')
        elif key in remembered and (remembered[key] is None or remembered[key] not in taken):
            give(i, remembered[key], True, 'Same as your last import')
        elif key in ROW_NUMBER_HEADINGS:
            give(i, None, True, 'Looks like a row number')
    for i, key in enumerate(keys):
        if guesses[i] is None:
            exact = [f for f in exact_words if key in exact_words[f] and f not in taken]
            exact = [f for f in exact if _fits(f, samples_of[i])]
            if exact:
                give(i, exact[0], True, 'The heading matches')

    # 2. headings that contain a known heading, then what the values look like
    for i, key in enumerate(keys):
        if guesses[i] is not None:
            continue
        words = set(key.split())
        blocked = any(h in key for h in STOP_HINTS)
        loose = [] if blocked else [
            (f, w) for f, ws in synonyms.items() if f not in NO_LOOSE and f not in taken for w in ws
            if (len(norm(w).split()) >= 2 or norm(w) in SAFE_WORDS) and set(norm(w).split()) <= words
            and _fits(f, samples_of[i])]
        if loose:
            give(i, max(loose, key=lambda fw: len(fw[1]))[0], False, 'The heading looks like this')
            continue
        hint = None if blocked else _content_hint(kind, samples_of[i])
        if hint and hint not in taken:
            give(i, hint, False, 'The values look like this')
            continue
        give(i, None, False, '')

    return [{'index': i, 'heading': headings[i], 'field': guesses[i]['field'], 'sure': guesses[i]['sure'],
             'why': guesses[i]['why'], 'samples': samples_of[i]} for i in range(len(headings))]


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
