"""Importing students: check the whole file, ask about anything unclear, then save in small groups."""
import logging
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.billing.services import check_capacity
from apps.classes.models import Class, Level
from apps.fees.services import FeeService
from apps.guardian.models import GuardianStudent
from apps.guardian.services import generated_parent
from apps.history import person_has_history
from apps.students.models import StudentProfile
from apps.accounts.hashing import hash_generated
from apps.audit.signals import batched_activity_log
from apps.students.logins import new_credentials
from apps.students.serializers import (free_username, new_password, next_admission_no, next_admission_nos, parent_login,
                                       sanitize_admission, student_credentials, taken_usernames)

from . import columns, engine, values
from .reader import MAX_ROWS

logger = logging.getLogger(__name__)


def _class_decision(config, raw):
    return (config.get('class_decisions') or {}).get(values.class_key(raw))


def build_plan(record, config, allowed_class_ids=None):
    """Check every row and answer: what would be added, what is wrong, and what must be decided.

    Nothing is saved. `config` is what the person chose on screen (see ``ImportRecord.config``).
    `allowed_class_ids` limits a form teacher to their own classes.
    """
    school = record.school
    mapping = {str(k): v for k, v in (config.get('mapping') or {}).items()}
    headings, body = engine.sheet_table(record, int(config.get('sheet', 0)), int(config.get('header_row', 0)))
    fixes = config.get('row_fixes') or {}
    name_order = config.get('name_order') or 'first_last'
    date_order = config.get('date_order')
    default_class = config.get('default_class')
    allow_create = allowed_class_ids is None

    problems = columns.missing_for('students', mapping)
    if len(body) > MAX_ROWS:
        problems.append(f'The file has more than {MAX_ROWS} students. Split it into smaller files.')
    if not body:
        problems.append('There are no students below the heading row.')

    classes = list(Class.objects.filter(school=school))
    resolver = values.ClassResolver(classes, list(Level.objects.filter(school=school)))
    default = next((c for c in classes if str(c.pk) == str(default_class)), None) if default_class else None
    by_id = {str(c.pk): c for c in classes}

    existing_adm = {(p.admission_no or '').lower(): p for p in
                    StudentProfile.objects.filter(school=school, admission_no__isnull=False).select_related('user')}
    existing_names = {}
    for p in StudentProfile.objects.filter(school=school).select_related('user'):
        existing_names.setdefault((p.user.first_name.strip().lower(), p.user.last_name.strip().lower(),
                                   p.class_group_id), p)

    questions, rows, seen_adm, seen_names = [], [], set(), {}
    ambiguous_example = None
    class_groups = {}                              # raw class text -> info for the decision list

    for number, cells in body:
        data = engine.cells_by_field(cells, mapping)
        data.update({k: str(v) for k, v in (fixes.get(str(number)) or {}).items()})
        issues, warnings = [], []
        fix = []                                  # which boxes the person should be given to put this row right
        if 'full_name' in (fixes.get(str(number)) or {}):
            for part in ('first_name', 'last_name', 'other_names'):
                data.pop(part, None)              # a typed name replaces the columns

        # name: separate parts win; a single full-name column is split by the chosen order
        part_first, part_last = data.get('first_name', ''), data.get('last_name', '')
        other, full = data.get('other_names', ''), data.get('full_name', '')
        if part_first or part_last or other:
            first = values.clean_name(' '.join(x for x in (part_first, other) if x))
            last = values.clean_name(part_last)
            if not first and full:
                first, last = values.split_name(full, name_order)
        elif full:
            first, last = values.split_name(full, name_order)
        else:
            first = last = ''
        if not (first or last):
            issues.append('There is no name on this row.')
            fix.append('full_name')
        if first and not last:
            warnings.append('Only one name was found.')

        gender = values.clean_gender(data.get('gender', ''))
        if gender is None:
            warnings.append(f'Gender "{data.get("gender")}" was not understood, so it is left empty.')
            gender = ''

        dob = None
        raw_dob = data.get('date_of_birth', '')
        if raw_dob:
            if values.date_is_ambiguous(raw_dob) and not date_order:
                ambiguous_example = ambiguous_example or raw_dob
            dob, problem = values.parse_date(raw_dob, date_order or 'dmy')
            if problem:
                warnings.append(problem + ' It is left empty.')
                dob = None

        phone, phone_warning = values.clean_phone(data.get('guardian_phone', ''))
        if phone_warning:
            warnings.append(phone_warning)
        email, email_problem = values.clean_email(data.get('guardian_email', ''))
        if email_problem:
            warnings.append(email_problem + ' It is left empty.')

        status_text = data.get('status', '')
        student_status = values.clean_status(status_text)
        if student_status is None:
            warnings.append(f'The status "{status_text}" was not understood, so the student is added as active.')
            student_status = 'active'

        # class
        class_raw = data.get('class') or ' '.join(x for x in (data.get('level'), data.get('arm')) if x)
        class_id, class_create = None, None
        if class_raw:
            match = resolver.resolve(class_raw)
            decision = _class_decision(config, class_raw)
            if decision == 'skip':
                issues.append(f'You chose to leave out students in "{class_raw}".')
                fix.append('class')
            elif decision and decision not in ('create',) and decision in by_id:
                class_id = decision
            elif match.state == 'found':
                class_id = str(match.klass.pk)
                if match.note:
                    warnings.append(match.note)
            elif match.state == 'missing':
                info = class_groups.setdefault(values.class_key(class_raw), {
                    'raw': class_raw, 'key': values.class_key(class_raw), 'name': match.name,
                    'year_group': match.year_group, 'arm': match.arm, 'count': 0, 'state': 'missing',
                    'reason': match.reason or match.note, 'options': []})
                info['count'] += 1
                if decision == 'create' and allow_create:
                    class_create = match.name
                else:
                    issues.append(f'The class "{class_raw}" does not exist yet.')
                    fix.append('class')
            else:
                info = class_groups.setdefault(values.class_key(class_raw), {
                    'raw': class_raw, 'key': values.class_key(class_raw), 'name': '', 'year_group': '', 'arm': '',
                    'count': 0, 'state': 'unclear', 'reason': match.reason,
                    'options': match.options})
                info['count'] += 1
                issues.append(match.reason)
                fix.append('class')
        elif default is not None:
            class_id = str(default.pk)
        else:
            warnings.append('No class, so this student is added without one.')

        if class_id is not None and allowed_class_ids is not None and class_id not in {str(c) for c in allowed_class_ids}:
            issues.append('That class is not one of yours.')
            fix.append('class')

        # admission number
        adm = data.get('admission_no', '').strip()
        status, reason = 'add', ''
        if adm:
            key = adm.lower()
            if len(adm) > 50:
                issues.append('The admission number is too long (the most is 50 characters).')
                fix.append('admission_no')
            elif key in seen_adm:
                issues.append(f'The admission number {adm} is on this file twice.')
                fix.append('admission_no')
            elif key in existing_adm:
                status, reason = 'skip', f'{adm} is already a student of your school ({existing_adm[key].user.get_full_name()}).'
            seen_adm.add(key)
        if status == 'add' and (first or last) and not issues:
            name_key = (first.lower(), last.lower(), class_id and by_id[class_id].pk)
            twin = existing_names.get(name_key) or seen_names.get(name_key)
            if twin is not None and str(number) not in {str(r) for r in config.get('add_duplicates') or []}:
                status = 'skip'
                reason = ('Possibly the same student as one you already have'
                          if not isinstance(twin, int) else f'Possibly the same student as row {twin}')
                reason += ' (same name and class). Choose Add anyway if they are different.'
            seen_names.setdefault(name_key, number)

        if issues:
            status, reason = 'problem', ' '.join(issues)
        rows.append({
            'row': number, 'status': status, 'reason': reason, 'warnings': warnings, 'fix': fix if status == 'problem' else [],
            'first': first, 'last': last, 'name': f'{first} {last}'.strip(), 'gender': gender,
            'dob': dob.isoformat() if dob else '', 'class_raw': class_raw, 'class_id': class_id,
            'class_create': class_create, 'admission_no': adm,
            'guardian_name': values.clean_name(data.get('guardian_name', '')), 'guardian_phone': phone,
            'guardian_email': email, 'student_status': student_status,
        })

    if ambiguous_example and not date_order:
        questions.append({
            'key': 'date_order',
            'text': f'Some dates, like "{ambiguous_example}", could be day first or month first. Which is right?',
            'choices': [{'value': 'dmy', 'label': 'Day first (3 April = 03/04)'},
                        {'value': 'mdy', 'label': 'Month first (4 March = 03/04)'}],
        })

    # classes that would be made, and the ones still waiting for a decision
    undecided = [g for g in class_groups.values() if g['state'] == 'missing' and
                 _class_decision(config, g['raw']) is None]
    unclear = [g for g in class_groups.values() if g['state'] == 'unclear' and _class_decision(config, g['raw']) is None]
    to_create = {}
    for r in rows:
        if r['class_create'] and r['status'] == 'add':
            to_create.setdefault(r['class_create'].lower(), {'name': r['class_create'], 'count': 0})['count'] += 1

    siblings = _sibling_groups(school, rows, config)
    add_rows = [r for r in rows if r['status'] == 'add']
    problem_rows = [r for r in rows if r['status'] == 'problem']
    skip_problems = bool(config.get('skip_problem_rows'))
    blockers = list(problems)
    if questions:
        blockers.append('Answer the question about dates first.')
    if undecided or unclear:
        blockers.append('Decide what to do about the classes that were not found.')
    if problem_rows and not skip_problems:
        blockers.append('Fix the rows with problems, or choose to leave them out.')
    if not add_rows:
        blockers.append('There is no student to add yet.')
    return {
        'rows': rows,
        'summary': {
            'total': len(rows), 'to_add': len(add_rows), 'skipped': len([r for r in rows if r['status'] == 'skip']),
            'problems': len(problem_rows), 'classes_to_create': sorted(to_create.values(), key=lambda c: c['name']),
        },
        'questions': questions,
        'class_decisions_needed': sorted(undecided + unclear, key=lambda g: g['raw']),
        'siblings': siblings,
        'blockers': blockers,
        'can_run': not blockers,
    }


def _sibling_groups(school, rows, config):
    """Groups of students who share a parent phone number or email. Only an admin's yes joins them."""
    confirmed = set(config.get('sibling_confirmed') or [])
    groups = {}
    for r in rows:
        if r['status'] != 'add':
            continue
        for kind, value in (('phone', r['guardian_phone']), ('email', r['guardian_email'])):
            if value and (kind != 'phone' or (len(value) == 11 and value.startswith('0'))):
                groups.setdefault(f'{kind}:{value}', {'file': [], 'existing': []})['file'].append(r)
    if not groups:
        return []
    wanted = {k.split(':', 1)[1]: k for k in groups}
    for p in StudentProfile.objects.filter(school=school).select_related('user', 'class_group'):
        for value in (p.guardian_phone, p.guardian_email):
            key = wanted.get(str(value or '').strip().lower() if '@' in str(value or '') else
                             values.clean_phone(value)[0])
            if key:
                groups[key]['existing'].append({
                    'id': str(p.user_id), 'name': p.user.get_full_name(),
                    'class': p.class_group.name if p.class_group else '', 'admission_no': p.admission_no or ''})
    out = []
    for key, g in groups.items():
        if len(g['file']) + len(g['existing']) < 2:
            continue
        out.append({
            'key': key, 'confirmed': key in confirmed,
            'label': ('Parent phone ' if key.startswith('phone') else 'Parent email ') + key.split(':', 1)[1],
            'guardian_name': next((r['guardian_name'] for r in g['file'] if r['guardian_name']), ''),
            'rows': [{'row': r['row'], 'name': r['name'], 'class': r['class_raw']} for r in g['file']],
            'existing': g['existing'],
        })
    return sorted(out, key=lambda g: g['label'])


# ----------------------------------------------------------------------- saving

def _make_student(school, row, class_by_name, confirmed, parents, credentials=(None, None), adm=None, taken=None, billing=None):
    """Create one student and their logins. Returns the details to hand out.

    ``credentials`` is a ready (password, hash) pair for the student and one for a new parent login, made together
    for the whole chunk so the hashing runs in parallel. A chunk also passes ``adm`` (the admission number to use when the
    row has none), ``taken`` (the usernames already in use, looked up once) and ``billing`` (a list to collect the new
    students in, so their fees are billed together afterwards). Left out, each is worked out here, one student at a time."""
    first, last = row['first'], row['last']
    adm = row['admission_no'] or adm or next_admission_no(school)
    if taken is None:
        username, email, password = student_credentials(school, adm)
    else:
        username, email, password = free_username(f'student.{sanitize_admission(adm)}', object(), taken), '', new_password()
    user = User(school=school, username=username, email=email, first_name=first[:150], last_name=last[:150],
                gender=row['gender'] or None, role='student')
    if row['dob']:
        user.date_of_birth = datetime.strptime(row['dob'], '%Y-%m-%d').date()
    student_credential, parent_credential = credentials
    if student_credential:
        password, user.password = student_credential
    else:
        user.password = hash_generated(password)
    user.save()
    class_id = row['class_id'] or (class_by_name.get(row['class_create'].lower()) if row['class_create'] else None)
    StudentProfile.objects.create(
        user=user, school=school, admission_no=adm, class_group_id=class_id,
        guardian_name=row['guardian_name'] or None, guardian_phone=row['guardian_phone'] or None,
        guardian_email=row['guardian_email'] or None,
        student_status=row.get('student_status') or 'active')
    key = next((k for k in (f'phone:{row["guardian_phone"]}', f'email:{row["guardian_email"]}')
                if k in confirmed and (row['guardian_phone'] or row['guardian_email'])), None)
    parent_password, shared_with = '', ''
    if key and key in parents:
        GuardianStudent.objects.get_or_create(guardian_id=parents[key]['id'], student=user)
        shared_with = parents[key]['admission_no']
    else:
        parent_password = parent_login(user, credential=parent_credential, known=None, taken=taken)   # a new student has no parent yet
        if key:
            link = generated_parent(student=user)
            if link is not None:
                parents[key] = {'id': str(link.pk), 'admission_no': adm}
    if billing is None:
        FeeService.invoice_student(user)
    else:
        billing.append(user)
    return user, {'admission_no': adm, 'email': email, 'password': password,
                  'parent_password': parent_password, 'shares_parent_with': shared_with}


def run_chunk(record, size=20):
    """Save the next ``size`` students. Safe to call again after a dropped connection: a student
    that was saved is never saved twice. Returns what was made in this call, with passwords."""
    plan = record.data().get('plan') or {}
    rows = plan.get('rows') or []
    results = record.results or {}
    done = results.setdefault('rows', {})
    parents = results.setdefault('parents', {})
    confirmed = set((record.config or {}).get('sibling_confirmed') or [])
    school = record.school

    todo = [r for r in rows if r['status'] == 'add' and str(r['row']) not in done]
    if record.status == 'planned':
        with transaction.atomic():
            check_capacity(school, len(todo))
            by_name = _make_classes(record, plan, results)
        record.status = 'running'
    else:
        by_name = {c.name.lower(): str(c.pk) for c in Class.objects.filter(school=school)}

    made = []
    batch = todo[:size]
    ready = new_credentials(2 * len(batch))            # all the passwords hashed at once, not one student at a time
    pool = next_admission_nos(school, sum(1 for r in batch if not r['admission_no']))   # numbers for the rows that have none
    numbers = [r['admission_no'] or pool[sum(1 for x in batch[:i] if not x['admission_no'])] for i, r in enumerate(batch)]
    taken = taken_usernames(f'{kind}.{sanitize_admission(n)}' for n in numbers for kind in ('student', 'parent'))
    billing = []
    for i, row in enumerate(batch):
        try:
            with transaction.atomic(), batched_activity_log():
                user, details = _make_student(school, row, by_name, confirmed, parents, (ready[2 * i], ready[2 * i + 1]),
                                              adm=numbers[i], taken=taken, billing=billing)
            done[str(row['row'])] = {'status': 'created', 'id': str(user.pk), 'admission_no': details['admission_no']}
            made.append({'row': row['row'], 'name': row['name'], 'class': row['class_raw'], **details})
        except Exception as error:                                   # one bad row never stops the others
            done[str(row['row'])] = {'status': 'failed', 'error': str(error)[:300]}
    _bill_fees(billing)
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


def _bill_fees(students):
    """Bill the students a chunk just made, all together. If that fails, try one by one so one problem
    does not leave the whole chunk unbilled."""
    if not students:
        return
    try:
        with transaction.atomic():
            FeeService.invoice_students(students)
    except Exception:
        for student in students:
            try:
                FeeService.invoice_student(student)
            except Exception:
                logger.exception('Could not bill fees for imported student %s', student.pk)


def _make_classes(record, plan, results):
    """Create the classes the person agreed to. A class that already exists is reused."""
    school = record.school
    wanted = {}
    for r in plan['rows']:
        if r['class_create'] and r['status'] == 'add':
            wanted[r['class_create'].lower()] = r['class_create']
    existing = {c.name.lower(): c for c in Class.objects.filter(school=school)}
    resolver = values.ClassResolver(list(existing.values()), list(Level.objects.filter(school=school)))
    made = results.setdefault('classes', [])
    for lower, name in wanted.items():
        if lower in existing:
            continue
        match = resolver.resolve(name)
        year_group = match.year_group or (values.parse_level_arm(name)[0] or '')
        row = Class.objects.create(school=school, name=name, year_group=year_group or None,
                                   arm=(match.arm or None), academic_year=school.current_academic_year)
        existing[lower] = row
        made.append(str(row.pk))
    return {k: str(v.pk) for k, v in existing.items()}


def undo(record):
    """Remove the students this import made, unless they already have marks, attendance or payments.
    Classes this import made are removed when they are empty. Returns what was removed and kept."""
    results = record.results or {}
    ids = [v['id'] for v in (results.get('rows') or {}).values() if v['status'] == 'created']
    removed, kept = 0, []
    with transaction.atomic():
        for user in User.objects.filter(pk__in=ids, school=record.school, role='student'):
            if person_has_history(user):
                kept.append(user.get_full_name())
                continue
            parents = list(User.objects.filter(role='parent', ward_links__student=user))
            user.delete()
            for parent in parents:
                if not parent.ward_links.exists():
                    parent.delete()
            removed += 1
        classes_removed = 0
        for cls in Class.objects.filter(pk__in=results.get('classes') or [], school=record.school):
            if not StudentProfile.objects.filter(class_group=cls).exists():
                cls.delete()
                classes_removed += 1
    record.status = 'undone'
    record.save(update_fields=['status'])
    return {'removed': removed, 'kept': kept, 'classes_removed': classes_removed}
