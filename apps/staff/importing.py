"""Staff import: the whole file is checked first; then every row is saved, or none.

Because an email that already has an account is refused, sending the same file twice cannot
make second accounts. Passwords are returned once and never logged.
"""
import csv
import io
import secrets
import string
import uuid
from datetime import datetime

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import transaction
from rest_framework.exceptions import APIException

from apps.accounts.models import User
from apps.accounts.ranks import require_may_manage
from .models import StaffProfile, TeacherProfile
from .serializers import StaffSerializer

MAX_ROWS = 500
NEEDED = {'first_name', 'last_name', 'email'}


def _as_date(value):
    for pattern in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    return None


def _message(error):
    detail = error.detail
    if isinstance(detail, dict):
        detail = list(detail.values())
    if isinstance(detail, list):
        return ' '.join(str(v[0] if isinstance(v, list) else v) for v in detail)
    return str(detail)


def read_file(actor, text):
    """Returns ``(rows, errors, warnings)``. Nothing is saved."""
    reader = csv.DictReader(io.StringIO(str(text or '').lstrip('﻿')))
    reader.fieldnames = [(f or '').strip().lower() for f in (reader.fieldnames or [])]
    if not NEEDED <= set(reader.fieldnames):
        return [], ['The first row must name the columns first_name, last_name and email.'], []
    lines = list(reader)
    if not lines:
        return [], ['The file has no staff in it.'], []
    if len(lines) > MAX_ROWS:
        return [], [f'The file has more than {MAX_ROWS} rows. Split it into smaller files.'], []

    rows, errors, warnings, seen = [], [], [], set()
    for number, raw in enumerate(lines, start=2):
        cell = {k: (v or '').strip() for k, v in raw.items() if k}
        email = cell.get('email', '').lower()
        try:
            if not cell.get('first_name') or not cell.get('last_name'):
                raise ValueError('missing first_name or last_name')
            if not email:
                raise ValueError('email is required')
            try:
                validate_email(email)
            except DjangoValidationError:
                raise ValueError(f'"{email}" is not an email address')
            if email in seen:
                raise ValueError(f'{email} is in the file twice')
            seen.add(email)
            if User.objects.filter(email__iexact=email).exists():
                raise ValueError(f'{email} already has an account')
            title = cell.get('role') or 'Teacher'
            role = StaffSerializer._map_role(title)
            require_may_manage(actor, role)
        except ValueError as error:
            errors.append(f'Row {number}: {error}')
            continue
        except APIException as error:
            errors.append(f'Row {number}: {_message(error)}')
            continue
        joined = _as_date(cell.get('date_joined', ''))
        if cell.get('date_joined') and joined is None:
            warnings.append(f'Row {number}: the date "{cell["date_joined"]}" could not be read, '
                            'so it will be left empty.')
        rows.append({'cell': cell, 'email': email, 'role': role, 'title': title, 'joined': joined})
    return rows, errors, warnings


def describe(rows):
    names = dict(User._meta.get_field('role').choices)
    return [{'name': f'{r["cell"]["first_name"]} {r["cell"]["last_name"]}', 'email': r['email'],
             'role': names.get(r['role'], r['role'])} for r in rows]


@transaction.atomic
def create_all(school, rows):
    """Make every account with a working login. Any failure undoes all of them."""
    credentials = []
    for row in rows:
        cell = row['cell']
        password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
        user = User.objects.create_user(
            username=f'staff_{uuid.uuid4().hex[:12]}', first_name=cell['first_name'],
            last_name=cell['last_name'], email=row['email'], phone=cell.get('phone', ''),
            role=row['role'], school=school, password=password)
        user.must_change_password = True
        user.save(update_fields=['must_change_password'])
        profile = {'user': user, 'school': school, 'qualification': cell.get('qualification') or None,
                   'subjects': cell.get('subjects', ''), 'date_joined': row['joined'], 'status': 'active'}
        if row['role'] == 'teacher':
            TeacherProfile.objects.create(**profile)
        else:
            StaffProfile.objects.create(designation=cell.get('designation') or row['title'], **profile)
        credentials.append({'name': f'{cell["first_name"]} {cell["last_name"]}', 'email': row['email'],
                            'password': password, 'role': user.get_role_display()})
    return credentials
