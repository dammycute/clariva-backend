"""Who may enter marks for a subject or class.

The rule itself is in apps.teaching: a subject's teacher (its default, or the one given to a
class) and a class's form teacher.
"""

ADMIN_WRITE_ROLES = {'super_admin', 'school_admin', 'admin_officer', 'principal'}


def may_enter_marks(user, subject, student=None, class_obj=None):
    """Admins always. A teacher for the subject in the student's class (apps.teaching), or the
    form teacher of that class for any subject."""
    from apps.teaching import teaches
    role = getattr(user, 'role', None)
    if role in ADMIN_WRITE_ROLES:
        return True
    if role != 'teacher':
        return False
    if class_obj is None and student is not None:
        profile = getattr(student, 'student_profile', None)
        class_obj = getattr(profile, 'class_group', None) if profile else None
    if class_obj is not None and class_obj.form_teacher_id == user.id:
        return True
    return teaches(user, subject, class_obj)


def may_change_grade(user, grade):
    """Who may change or delete a saved row: the same rule, read from the row as it is now.

    Checking the stored row (not only the values being sent) is what stops a teacher taking
    another class's row over by rewriting its student or subject.
    """
    return may_enter_marks(user, grade.subject, student=grade.student)
