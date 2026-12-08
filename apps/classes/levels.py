"""The level template, and the rules that turn a school into its starting levels (plan S3)."""
from .models import Level

# Early years to senior secondary, in the order a child moves through them.
TEMPLATE = [
    ('early_years', ['Creche', 'Nursery 1', 'Nursery 2', 'Kindergarten']),
    ('primary', [f'Primary {n}' for n in range(1, 7)]),
    ('junior_secondary', ['JSS1', 'JSS2', 'JSS3']),
    ('senior_secondary', ['SS1', 'SS2', 'SS3']),
]
SECTIONS = [section for section, _ in TEMPLATE]
SECONDARY = ['junior_secondary', 'senior_secondary']


def sections_for(school_type):
    """Which sections start switched on, from the type chosen at sign-up. Secondary if unsure."""
    kind = (school_type or '').lower()
    if 'tutorial' in kind:          # JAMB / WAEC students are in senior secondary
        return ['senior_secondary']
    if 'mixed' in kind:
        return list(SECTIONS)
    if 'nursery' in kind:
        return ['early_years']
    if 'primary' in kind:
        return ['primary']
    return list(SECONDARY)


def used_year_groups(school):
    """Every year group typed on a class, subject or fee item of this school."""
    from apps.exams.models import Subject
    from apps.fees.models import FeeItem
    from .models import Class
    found = set()
    for model in (Class, Subject, FeeItem):
        values = model.objects.filter(school=school).values_list('year_group', flat=True)
        found.update(v.strip() for v in values if v and v.strip())
    return found


def create_default_levels(school, sections=None, keep_in_use=False):
    """Fill in the template for a school. Safe to run again: existing levels are left alone.

    `sections` are the ones switched on. `keep_in_use` also keeps any year group the school
    already typed somewhere, so nothing it uses disappears from a list.
    """
    on = set(sections if sections is not None else sections_for(school.school_type))
    existing = {l.name.lower(): l for l in Level.objects.filter(school=school)}
    order = 0
    chain, new = [], []
    for section, names in TEMPLATE:
        for name in names:
            order += 10
            level = existing.get(name.lower())
            if level is None:
                level = Level(school=school, section=section, name=name, order=order, is_active=section in on)
                existing[name.lower()] = level
                new.append(level)
            chain.append(level)
    relinked = []
    for current, following in zip(chain, chain[1:]):
        if current.next_level_id is None:
            current.next_level_id = following.id             # the id is made when the object is made
            if current not in new:
                relinked.append(current)
    # One insert for the new levels and one update for the old ones, not a save each.
    Level.objects.bulk_create(new)
    if relinked:
        Level.objects.bulk_update(relinked, ['next_level'])
    if keep_in_use:
        last = max([l.order for l in existing.values()] or [0])
        for name in sorted(used_year_groups(school), key=str.lower):
            if name.lower() in existing:
                continue
            last += 10
            existing[name.lower()] = Level.objects.create(
                school=school, section='junior_secondary', name=name[:20], order=last, is_active=True)
    return list(existing.values())


def class_name(level_name, arm):
    """The class name for a level and an arm: JSS1 + A is JSS1A; JSS1 + Gold is "JSS1 Gold".
    The import tool and the class builder both use this, so they always agree."""
    arm = ' '.join(str(arm or '').split())
    if not arm:
        return level_name
    if len(arm) <= 2:
        return f'{level_name}{arm.upper()}'
    return f'{level_name} {arm.title()}'
