"""A person's status decides whether their account works (owner rule R3).

``User.is_active`` is the one switch: sign-in, token refresh and tokens already handed out all
check it. This keeps the switch in step with the status on a staff or student profile, however
the status is saved (website, API, import or the Django admin).

It acts only when a status *changes between allowed and blocked*. An unrelated edit never turns
a switched-off account back on.

shortcut: ``QuerySet.update()`` on a profile skips signals. No code changes a status that way
today; call ``set_access`` if some ever does.
"""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from apps.guardian.models import GuardianStudent
from apps.staff.models import StaffProfile, TeacherProfile
from apps.students.models import StudentProfile

STAFF_BLOCKED = ('inactive',)
STUDENT_BLOCKED = ('inactive', 'withdrawn', 'transferred', 'suspended', 'graduated')
# A parent keeps access while the child is only suspended.
PARENT_BLOCKED = tuple(s for s in STUDENT_BLOCKED if s != 'suspended')


def _norm(status):
    return str(status or 'active').strip().lower()


def set_access(user, allowed):
    """Switch an account on or off. Switching off also ends its sign-ins."""
    if user.is_active == allowed:
        return
    user.is_active = allowed
    user.save(update_fields=['is_active'])
    if not allowed:
        end_all_sign_ins(user)
    if user.role not in ('student', 'parent'):
        from apps.messaging import events
        events.safely(events.access_changed, user, allowed)             # A9: staff are told by email


def end_all_sign_ins_many(users):
    """end_all_sign_ins for a list of people: the tokens are stopped in two queries, not two per token."""
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    from apps.accounts.sessions import end_session
    users = list(users)
    tokens = OutstandingToken.objects.filter(user__in=users).exclude(blacklistedtoken__isnull=False)
    BlacklistedToken.objects.bulk_create([BlacklistedToken(token=t) for t in tokens], ignore_conflicts=True)
    for user in users:
        end_session(user)


def end_all_sign_ins(user):
    """Stop every refresh token this account holds, and a student's device sessions."""
    from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

    from apps.accounts.sessions import end_session
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)
    end_session(user)


def parent_has_a_child_in_school(parent):
    statuses = StudentProfile.objects.filter(user__guardian_links__guardian=parent).values_list(
        'student_status', flat=True)
    return any(_norm(s) not in PARENT_BLOCKED for s in statuses)


def _field(sender):
    return 'student_status' if sender is StudentProfile else 'status'


@receiver(pre_save, sender=StudentProfile)
@receiver(pre_save, sender=TeacherProfile)
@receiver(pre_save, sender=StaffProfile)
def remember_old_status(sender, instance, raw=False, **kwargs):
    if raw:
        return
    if instance._state.adding:           # a new profile has no earlier status to look up
        instance._old_status = None
        return
    old = sender.objects.filter(pk=instance.pk).values_list(_field(sender), flat=True).first()
    instance._old_status = None if old is None else _norm(old)


@receiver(post_save, sender=StudentProfile)
@receiver(post_save, sender=TeacherProfile)
@receiver(post_save, sender=StaffProfile)
def apply_status(sender, instance, raw=False, **kwargs):
    if raw:
        return
    new = _norm(getattr(instance, _field(sender)))
    old = getattr(instance, '_old_status', None) or 'active'
    user = instance.user
    if sender is not StudentProfile:
        if (old in STAFF_BLOCKED) != (new in STAFF_BLOCKED):
            set_access(user, new not in STAFF_BLOCKED)
        return
    if (old in STUDENT_BLOCKED) != (new in STUDENT_BLOCKED):
        set_access(user, new not in STUDENT_BLOCKED)
    if (old in PARENT_BLOCKED) != (new in PARENT_BLOCKED):
        for link in GuardianStudent.objects.filter(student=user).select_related('guardian'):
            if link.guardian.role == 'parent':
                set_access(link.guardian, parent_has_a_child_in_school(link.guardian))


@receiver(post_save, sender=GuardianStudent)
def block_a_new_parent_of_a_gone_child(sender, instance, created, raw=False, **kwargs):
    """Linking (or making) a parent login must not open a door for a child who has left."""
    if created and not raw and instance.guardian.role == 'parent'             and not parent_has_a_child_in_school(instance.guardian)             and StudentProfile.objects.filter(user=instance.student).exists():
        set_access(instance.guardian, False)
