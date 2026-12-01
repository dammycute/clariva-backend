"""Who may create, change, delete or reset whom (owner rule R2).

* Only the platform admin manages school admins.
* A school admin manages everyone else in their school.
* An admin officer or principal manages neither school admins, nor each other, nor themselves.

Use these for every route that can change another person's account.
"""
from rest_framework.exceptions import PermissionDenied

_BELOW_LEADERS = ('teacher', 'bursary', 'student', 'parent')

MANAGEABLE = {
    'school_admin': ('principal', 'admin_officer') + _BELOW_LEADERS,
    'principal': _BELOW_LEADERS,
    'admin_officer': _BELOW_LEADERS,
}


def may_manage_role(actor, role):
    if getattr(actor, 'role', None) == 'super_admin':
        return True
    return role in MANAGEABLE.get(getattr(actor, 'role', None), ())


def require_may_manage(actor, role):
    if not may_manage_role(actor, role):
        if role == 'school_admin':
            raise PermissionDenied('Only the platform admin can manage school admin accounts.')
        raise PermissionDenied('You cannot manage accounts with that role.')


def require_not_last_school_admin(target):
    """A school must keep at least one school admin who can sign in."""
    if target.role != 'school_admin' or not target.school_id or not target.is_active:
        return
    others = type(target).objects.filter(school_id=target.school_id, role='school_admin', is_active=True)
    if not others.exclude(pk=target.pk).exists():
        raise PermissionDenied('This is the school\'s only working school admin. Add another one first.')
