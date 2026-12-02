"""Making and renewing student and parent logins. Shared by the students screen and the import tool.

Passwords are returned once to the caller and are never stored or logged in plain text.
"""
import re

from django.db import transaction

from apps.accounts.access_status import end_all_sign_ins
from apps.accounts.models import User
from apps.guardian.services import generated_parent
from .serializers import has_login, new_password, parent_login, platform_domain


def _slug(admission_no):
    return str(admission_no).replace('/', '-').replace(' ', '-').replace('.', '-').lower()


def give_login(student):
    """A new login for a student who has none. Returns the details to hand out."""
    sp = getattr(student, 'student_profile', None)
    identifier = sp.admission_no if sp and sp.admission_no else str(student.id)
    suffix = _slug(identifier)
    base = f'student.{suffix}'
    username, n = base, 1
    while User.objects.filter(username=username).exclude(pk=student.pk).exists():
        username = f'{base}{n}'
        n += 1
    email = f'{suffix}@{student.school.subdomain}.{platform_domain()}'
    password = new_password()
    student.username = username
    student.email = email
    student.set_password(password)
    student.save()
    return {'admission_no': identifier, 'email': email, 'password': password}


def regenerate(students, include_parents=False):
    """New passwords for students who have a login (a login is made for those who have none).

    Old passwords and sign-ins stop working. Students with no admission number are skipped.
    """
    logins = []
    with transaction.atomic():
        for student in students:
            profile = getattr(student, 'student_profile', None)
            if not (profile and profile.admission_no):
                continue
            if has_login(student):
                password = new_password()
                student.set_password(password)
                student.save(update_fields=['password'])
                end_all_sign_ins(student)
                details = {'admission_no': profile.admission_no, 'email': student.email, 'password': password}
            else:
                details = give_login(student)
            parent_password = ''
            if include_parents:
                parent = generated_parent(student=student)
                parent_password = parent_login(student, reset=True)
                if parent is not None:
                    end_all_sign_ins(parent)
            logins.append({'name': student.get_full_name(), **details, 'parent_password': parent_password})
    return logins
