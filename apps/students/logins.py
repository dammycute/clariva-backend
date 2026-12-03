"""Making and renewing student and parent logins. Shared by the students screen and the import tool.

Passwords are returned once to the caller and are never stored or logged in plain text.

A class is made in one pass: the people, their parents and the usernames in use are looked up once; all the
passwords are hashed at the same time (see apps.accounts.hashing); and the activity log is written in one go.
"""
from django.db import transaction

from apps.accounts.access_status import end_all_sign_ins_many
from apps.accounts.hashing import hash_generated, hash_many
from apps.audit.signals import batched_activity_log
from apps.guardian.services import generated_parents
from .serializers import free_username, has_login, new_password, parent_login, taken_usernames


def _slug(admission_no):
    return str(admission_no).replace('/', '-').replace(' ', '-').replace('.', '-').lower()


def _identifier(student):
    sp = getattr(student, 'student_profile', None)
    return sp.admission_no if sp and sp.admission_no else str(student.id)


def new_credentials(count):
    """`count` fresh (password, hash) pairs, hashed at the same time."""
    passwords = [new_password() for _ in range(count)]
    return list(zip(passwords, hash_many(passwords)))


def give_login(student, credential=None, taken=None):
    """A new login for a student who has none. Returns the details to hand out.

    A batch passes a ready (password, hash) pair and the usernames already in use."""
    identifier = _identifier(student)
    base = f'student.{_slug(identifier)}'
    username = free_username(base, student.pk, taken if taken is not None else taken_usernames([base]))
    password, hashed = credential or (lambda p: (p, hash_generated(p)))(new_password())
    student.username = username
    student.password = hashed
    student.save(update_fields=['username', 'password'])
    return {'admission_no': identifier, 'email': student.email, 'password': password}


def _has_admission(student):
    profile = getattr(student, 'student_profile', None)
    return bool(profile and profile.admission_no)


def make_missing(students):
    """Make whatever is missing for these students: a student login, a parent login, or both. A password of
    '' in a row means that login already existed and was left alone."""
    students = list(students)
    parents = generated_parents(students)
    need_login = [s for s in students if not has_login(s)]
    need_parent = [s for s in students if _has_admission(s) and parents[s.pk] is None]
    made = iter(new_credentials(len(need_login) + len(need_parent)))
    login_credential = {s.pk: next(made) for s in need_login}
    parent_credential = {s.pk: next(made) for s in need_parent}
    taken = taken_usernames([f'student.{_slug(_identifier(s))}' for s in need_login]
                            + [f'parent.{_slug(_identifier(s))}' for s in need_parent])
    created = []
    with transaction.atomic(), batched_activity_log():
        for student in students:
            if student.pk in login_credential:
                details = give_login(student, login_credential[student.pk], taken)
            else:
                details = {'admission_no': student.student_profile.admission_no, 'email': student.email, 'password': ''}
            details['parent_password'] = parent_login(
                student, credential=parent_credential.get(student.pk), known=parents[student.pk], taken=taken)
            if details['password'] or details['parent_password']:
                created.append({'name': student.get_full_name(), **details})
    return created


def regenerate(students, include_parents=False):
    """New passwords for students who have a login (a login is made for those who have none).

    Old passwords and sign-ins stop working. Students with no admission number are skipped.
    """
    students = [s for s in students if _has_admission(s)]
    parents = generated_parents(students) if include_parents else {}
    need_login = [s for s in students if not has_login(s)]
    new_for = [s for s in students if has_login(s)]
    made = iter(new_credentials(len(students) + (len(students) if include_parents else 0)))
    credential = {s.pk: next(made) for s in students}
    parent_credential = {s.pk: next(made) for s in students} if include_parents else {}
    taken = taken_usernames([f'student.{_slug(_identifier(s))}' for s in need_login]
                            + ([f'parent.{_slug(_identifier(s))}' for s in students if parents[s.pk] is None]
                               if include_parents else []))
    logins, signed_out = [], []
    with transaction.atomic(), batched_activity_log():
        for student in students:
            if has_login(student):
                password, hashed = credential[student.pk]
                student.password = hashed
                student.save(update_fields=['password'])
                signed_out.append(student)
                details = {'admission_no': student.student_profile.admission_no, 'email': student.email, 'password': password}
            else:
                details = give_login(student, credential[student.pk], taken)
            parent_password = ''
            if include_parents:
                parent = parents[student.pk]
                parent_password = parent_login(student, reset=True, credential=parent_credential[student.pk],
                                               known=parent, taken=taken)
                if parent is not None:
                    signed_out.append(parent)
            logins.append({'name': student.get_full_name(), **details, 'parent_password': parent_password})
        end_all_sign_ins_many(signed_out)
    return logins
