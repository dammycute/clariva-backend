"""Importing staff: the same steps as students, with accounts and, if the file says so, the
subjects and classes each teacher has (as teaching assignments)."""
import re
import secrets
import string
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DRFValidationError

from apps.accounts.models import User
from apps.accounts.ranks import require_may_manage
from apps.classes.models import Class, Level, TeachingAssignment
from apps.exams.models import Subject
from apps.history import person_has_history
from apps.staff.models import StaffProfile, TeacherProfile
from apps.staff.serializers import StaffSerializer

from . import columns, engine, values
from .reader import MAX_ROWS

TEACHING = ('teacher', 'principal')


def _list(text):
    return [p.strip() for p in re.split(r'[,;/\n]| and ', str(text or ''), flags=re.I) if p.strip()]


def role_for_title(title):
    """(role, note) for a job title written any way. Exactly known titles are used as they are. Others
    are read for clear words only; anything unclear becomes a teacher, the account with the least
    power, and the note tells the person so they can change it. A school admin is never guessed."""
    try:
        return StaffSerializer._map_role(title), ''
    except DRFValidationError:
        pass
    low = ' '.join(re.sub(r'[^a-z]+', ' ', str(title).lower()).split())
    teacher = 'teacher'
    if re.search(r'\b(vice|vp|deputy|assistant|asst)\b', low):
        return teacher, f'"{title}" is added as a Teacher. Change the role later if they need more.'
    if re.search(r'\b(bursar|bursary|accountant)\b', low):
        return 'bursary', f'"{title}" is added as a Bursar.'
    if re.search(r'\b(principal|headmaster|headmistress|head teacher)\b', low) and 'head of' not in low:
        return 'principal', f'"{title}" is added as a Principal.'
    if re.search(r'\badmin(istrative)? officer\b', low):
        return 'admin_officer', f'"{title}" is added as an Admin Officer.'
    return teacher, f'"{title}" is added as a Teacher. Change the role later if needed.'


def _plain(text):
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(text).lower()).split())


def match_subject(name, known):
    """The school's own name for a subject written loosely: 'English Language' for 'English'. `known` is
    ``{plain name: actual name}``. None when nothing fits."""
    plain = _plain(name)
    if plain in known:
        return known[plain]
    close = [actual for key, actual in known.items() if key.startswith(plain + ' ') or plain.startswith(key + ' ')]
    return close[0] if len(set(close)) == 1 else None


def _message(error):
    detail = error.detail
    if isinstance(detail, dict):
        detail = list(detail.values())
    if isinstance(detail, list):
        return ' '.join(str(v[0] if isinstance(v, list) else v) for v in detail)
    return str(detail)


def build_plan(record, config, actor):
    school = record.school
    mapping = {str(k): v for k, v in (config.get('mapping') or {}).items()}
    headings, body = engine.sheet_table(record, int(config.get('sheet', 0)), int(config.get('header_row', 0)))
    fixes = config.get('row_fixes') or {}
    problems = columns.missing_for('staff', mapping)
    if len(body) > MAX_ROWS:
        problems.append(f'The file has more than {MAX_ROWS} rows. Split it into smaller files.')
    if not body:
        problems.append('There are no staff below the heading row.')

    classes = list(Class.objects.filter(school=school))
    resolver = values.ClassResolver(classes, list(Level.objects.filter(school=school)))
    known_subjects = {_plain(n): n for n in Subject.objects.filter(school=school).values_list('name', flat=True)}
    taken = {e.lower() for e in User.objects.filter(email__gt='').values_list('email', flat=True)}
    name_order = config.get('name_order') or 'first_last'

    rows, seen = [], set()
    for number, cells in body:
        data = engine.cells_by_field(cells, mapping)
        data.update({k: str(v) for k, v in (fixes.get(str(number)) or {}).items()})
        issues, warnings, status, reason = [], [], 'add', ''
        fix = []                                  # which boxes the person should be given to put this row right
        if 'full_name' in (fixes.get(str(number)) or {}):
            data.pop('first_name', None), data.pop('last_name', None)    # a typed name replaces the columns
        first, last = data.get('first_name', ''), data.get('last_name', '')
        if first or last:
            first, last = values.clean_name(first), values.clean_name(last)
        elif data.get('full_name'):
            first, last = values.split_name(data['full_name'], name_order)
        if not (first or last):
            issues.append('There is no name on this row.')
            fix.append('full_name')
        email, problem = values.clean_email(data.get('email', ''))
        if not data.get('email'):
            issues.append('The email is empty. Staff sign in with their email.')
            fix.append('email')
        elif problem:
            issues.append(problem)
            fix.append('email')
        elif email in seen:
            issues.append(f'{email} is on this file twice.')
            fix.append('email')
        elif email in taken:
            status, reason = 'skip', f'{email} already has an account.'
        seen.add(email)
        title = data.get('role', '')
        role = None
        try:
            role, role_note = role_for_title(title)
            require_may_manage(actor, role)
            if role_note:
                warnings.append(role_note)
        except APIException as error:
            issues.append(_message(error))
            fix.append('role')
        phone, phone_warning = values.clean_phone(data.get('phone', ''))
        if phone_warning:
            warnings.append(phone_warning)
        joined = None
        if data.get('date_joined'):
            joined, problem = values.parse_date(data['date_joined'], config.get('date_order') or 'dmy')
            if problem:
                warnings.append(problem + ' It is left empty.')

        subject_names, found_subjects = _list(data.get('subjects', '')), []
        for name in subject_names:
            actual = match_subject(name, known_subjects)
            if actual:
                found_subjects.append(actual.lower())
            else:
                warnings.append(f'The subject "{name}" is not one of your subjects, so it is left out.')
        class_ids = []
        for raw in _list(data.get('classes', '')):
            match = resolver.resolve(raw)
            if match.state == 'found':
                class_ids.append(str(match.klass.pk))
            else:
                warnings.append(f'The class "{raw}" was not found, so it is left out.')
        if issues:
            status, reason = 'problem', ' '.join(issues)
        rows.append({
            'row': number, 'status': status, 'reason': reason, 'warnings': warnings, 'fix': fix if status == 'problem' else [],
            'first': first, 'last': last, 'name': f'{first} {last}'.strip(), 'email': email, 'role': role,
            'title': title, 'phone': phone, 'qualification': data.get('qualification', ''),
            'joined': joined.isoformat() if joined else '', 'designation': title,
            'subjects_text': data.get('subjects', ''), 'subjects': found_subjects, 'class_ids': class_ids,
        })

    add_rows = [r for r in rows if r['status'] == 'add']
    problem_rows = [r for r in rows if r['status'] == 'problem']
    blockers = list(problems)
    if problem_rows and not config.get('skip_problem_rows'):
        blockers.append('Fix the rows with problems, or choose to leave them out.')
    if not add_rows:
        blockers.append('There is no staff member to add yet.')
    return {
        'rows': rows,
        'summary': {'total': len(rows), 'to_add': len(add_rows),
                    'skipped': len([r for r in rows if r['status'] == 'skip']), 'problems': len(problem_rows),
                    'with_classes': len([r for r in add_rows if r['subjects'] and r['class_ids']])},
        'questions': [], 'class_decisions_needed': [], 'siblings': [],
        'blockers': blockers, 'can_run': not blockers,
    }


def _make_staff(school, row):
    password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
    user = User.objects.create_user(
        username=f'staff_{uuid.uuid4().hex[:12]}', first_name=row['first'][:150], last_name=row['last'][:150],
        email=row['email'], phone=row['phone'], role=row['role'], school=school, password=password)
    user.must_change_password = True
    user.save(update_fields=['must_change_password'])
    profile = {'user': user, 'school': school, 'qualification': row['qualification'] or None,
               'subjects': row['subjects_text'], 'date_joined': row['joined'] or None, 'status': 'active'}
    if row['role'] == 'teacher':
        TeacherProfile.objects.create(**profile)
    else:
        StaffProfile.objects.create(designation=row['designation'] or user.get_role_display(), **profile)
    assigned = 0
    if row['role'] in TEACHING and row['subjects'] and row['class_ids']:
        for cls in Class.objects.filter(pk__in=row['class_ids'], school=school):
            for lower in row['subjects']:
                for subject in Subject.objects.filter(school=school, name__iexact=lower,
                                                      year_group__iexact=cls.year_group or ''):
                    TeachingAssignment.objects.get_or_create(school=school, teacher=user, subject=subject,
                                                             class_group=cls)
                    assigned += 1
    return user, {'email': row['email'], 'password': password, 'role': user.get_role_display(),
                  'assigned': assigned}


def run_chunk(record, size=20):
    plan = record.data().get('plan') or {}
    rows = plan.get('rows') or []
    results = record.results or {}
    done = results.setdefault('rows', {})
    todo = [r for r in rows if r['status'] == 'add' and str(r['row']) not in done]
    record.status = 'running' if record.status == 'planned' else record.status
    made = []
    for row in todo[:size]:
        try:
            with transaction.atomic():
                user, details = _make_staff(record.school, row)
            done[str(row['row'])] = {'status': 'created', 'id': str(user.pk), 'email': row['email']}
            made.append({'row': row['row'], 'name': row['name'], **details})
        except Exception as error:
            done[str(row['row'])] = {'status': 'failed', 'error': str(error)[:300]}
    record.results = results
    record.created_count = sum(1 for v in done.values() if v['status'] == 'created')
    record.failed_count = sum(1 for v in done.values() if v['status'] == 'failed')
    record.total = len([r for r in rows if r['status'] == 'add'])
    remaining = [r for r in rows if r['status'] == 'add' and str(r['row']) not in done]
    if not remaining:
        record.status = 'done'
        record.finished_at = timezone.now()
        record.save_data({'summary': {'created': record.created_count, 'failed': record.failed_count}})
    record.save()
    if not remaining and (record.total >= 20 or record.failed_count):
        from apps.messaging import events
        events.safely(events.import_finished, record)                  # D2: a large or troubled import
    return {'done': record.created_count + record.failed_count, 'total': record.total,
            'finished': not remaining, 'created': made,
            'failed': [{'row': int(k), 'error': v['error']} for k, v in done.items() if v['status'] == 'failed']}


def undo(record):
    """Remove the accounts this import made, unless they already did something in the system."""
    ids = [v['id'] for v in (record.results.get('rows') or {}).values() if v['status'] == 'created']
    removed, kept = 0, []
    with transaction.atomic():
        for user in User.objects.filter(pk__in=ids, school=record.school):
            if person_has_history(user):
                kept.append(user.get_full_name())
                continue
            user.delete()
            removed += 1
    record.status = 'undone'
    record.save(update_fields=['status'])
    return {'removed': removed, 'kept': kept, 'classes_removed': 0}
