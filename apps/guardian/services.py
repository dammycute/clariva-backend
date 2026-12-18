from django.db.models import Q

from .models import GuardianStudent

# Made-up addresses of the old phone-number parent accounts. Nothing makes these any more. The domain used to be
# spelled with one r; accounts made then keep that address (live data is not rewritten), so both are matched.
PARENT_EMAIL_DOMAIN = 'parent.clarriva.ng'
OLD_PARENT_EMAIL_DOMAINS = (PARENT_EMAIL_DOMAIN, 'parent.clariva.ng')


def _old_phone_parent():
    q = Q()
    for domain in OLD_PARENT_EMAIL_DOMAINS:
        q |= Q(guardian__email__iendswith='@' + domain)
    return q


def generated_parent(**child):
    """The parent account made along with a child's login, found by any filter on the link."""
    link = (GuardianStudent.objects.filter(guardian__role='parent', **child)
            .exclude(_old_phone_parent())   # old phone-number accounts
            .select_related('guardian').order_by('created_at').first())
    return link.guardian if link else None


def generated_parents(students):
    """{student id: their parent login or None} for many students, in one query. Same rule as generated_parent."""
    links = (GuardianStudent.objects.filter(guardian__role='parent', student__in=students)
             .exclude(_old_phone_parent())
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
