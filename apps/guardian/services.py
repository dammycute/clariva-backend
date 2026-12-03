from .models import GuardianStudent


def generated_parent(**child):
    """The parent account made along with a child's login, found by any filter on the link."""
    link = (GuardianStudent.objects.filter(guardian__role='parent', **child)
            .exclude(guardian__email__endswith='@parent.clariva.ng')   # old phone-number accounts
            .select_related('guardian').order_by('created_at').first())
    return link.guardian if link else None


def generated_parents(students):
    """{student id: their parent login or None} for many students, in one query. Same rule as generated_parent."""
    links = (GuardianStudent.objects.filter(guardian__role='parent', student__in=students)
             .exclude(guardian__email__endswith='@parent.clariva.ng')
             .select_related('guardian').order_by('created_at'))
    found = {}
    for link in links:
        found.setdefault(link.student_id, link.guardian)
    return {s.pk: found.get(s.pk) for s in students}


def link_siblings(students):
    """Give brothers and sisters one shared parent login.

    The first student who has a parent login (else the first listed) keeps theirs; each other
    child is linked to it, and a child's own separate parent login is removed when it belonged to
    that child alone. Passwords do not change. Returns the shared parent and how many logins were
    removed. Only an admin who has confirmed these are siblings should call this.
    """
    from django.db import transaction
    students = list(students)
    with transaction.atomic():
        shared, rest = None, []
        for student in students:
            parent = generated_parent(student=student)
            if shared is None and parent is not None:
                shared = parent
            else:
                rest.append((student, parent))
        if shared is None:
            return None, 0
        removed = 0
        for student, own in rest:
            GuardianStudent.objects.get_or_create(guardian=shared, student=student)
            if own is not None and own.pk != shared.pk:
                GuardianStudent.objects.filter(guardian=own, student=student).delete()
                if not own.ward_links.exists():
                    own.delete()
                    removed += 1
        return shared, removed
