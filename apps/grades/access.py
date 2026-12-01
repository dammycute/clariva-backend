"""Who may enter marks for a subject or class.

Until the role table is approved (Step 6/8), this uses the links that already exist:
the subject's own teacher, and the class's form teacher.
"""

ADMIN_WRITE_ROLES = {'super_admin', 'school_admin', 'admin_officer', 'principal'}


def may_enter_marks(user, subject, student=None, class_obj=None):
    role = getattr(user, 'role', None)
    if role in ADMIN_WRITE_ROLES:
        return True
    if role != 'teacher':
        return False
    if subject is not None and subject.teacher_id == user.id:
        return True
    if class_obj is None and student is not None:
        profile = getattr(student, 'student_profile', None)
        class_obj = getattr(profile, 'class_group', None) if profile else None
    return bool(class_obj and class_obj.form_teacher_id == user.id)


def may_change_grade(user, grade):
    """Who may change or delete a saved row: the same rule, read from the row as it is now.

    Checking the stored row (not only the values being sent) is what stops a teacher taking
    another class's row over by rewriting its student or subject.
    """
    return may_enter_marks(user, grade.subject, student=grade.student)
