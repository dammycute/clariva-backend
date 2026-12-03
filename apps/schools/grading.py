"""Which grading scale applies to a year group (plan S4, decision D3).

Order: the school's saved scale for the section, then the section's starting scale (primary,
early years), then the school's default scale. Secondary schools that changed nothing are
marked exactly as before.
"""
from .models import (
    GradingMethods, DEFAULT_COMPONENTS, DEFAULT_GRADE_BOUNDARIES, EARLY_YEARS_COMPONENTS, PRIMARY_COMPONENTS,
    PRIMARY_GRADE_BOUNDARIES, GradingConfig, SectionGrading,
)

STARTING_SCALES = {
    'primary': (PRIMARY_COMPONENTS, PRIMARY_GRADE_BOUNDARIES),
    'early_years': (EARLY_YEARS_COMPONENTS, []),
}


def section_of(school_id, year_group):
    """The section a year group belongs to in this school, or None when it is not one of its levels."""
    from apps.classes.models import Level
    if not school_id or not year_group:
        return None
    return (Level.objects.filter(school_id=school_id, name__iexact=str(year_group).strip())
            .values_list('section', flat=True).first())


def starting_scale(section):
    """An unsaved scale holding the section's starting values, or None for secondary."""
    if section not in STARTING_SCALES:
        return None
    components, boundaries = STARTING_SCALES[section]
    return SectionGrading(section=section, components=components, grade_boundaries=boundaries)


def default_scale(school_id):
    """The school's own default, read fresh; the built-in defaults when it never saved any."""
    config = GradingConfig.objects.filter(school_id=school_id).first() if school_id else None
    return config or GradingConfig(components=DEFAULT_COMPONENTS, grade_boundaries=DEFAULT_GRADE_BOUNDARIES)


class SubjectScale(GradingMethods):
    """A subject's own marks on top of the school's grade letters. Not saved; built when asked for."""
    is_subject_own = True

    def __init__(self, components, grade_boundaries):
        self.components = components
        self.grade_boundaries = grade_boundaries


def grading_for(school_id, year_group=None, section=None, subject=None):
    """The scale to mark a year group, or one subject of it, with. Always returns one."""
    base = _level_scale(school_id, year_group, section)
    if subject is not None:
        from apps.exams.models import SubjectGrading
        own = SubjectGrading.objects.filter(subject=subject).values_list('components', flat=True).first()
        if own:
            return SubjectScale(own, base.grade_boundaries)
    return base


def _level_scale(school_id, year_group=None, section=None):
    section = section or section_of(school_id, year_group)
    if section:
        saved = SectionGrading.objects.filter(school_id=school_id, section=section).first()
        if saved is not None:
            return saved
        started = starting_scale(section)
        if started is not None:
            return started
    return default_scale(school_id)


COMPONENT_KEYS = ('ca1', 'ca2', 'assignment', 'exam')


def check_subject_marks(components, base):
    """Plain-words errors for a subject's own split; empty when fine. Same rules as a school scale, and the total
    must match the school's, so a subject cannot be worth more or less than the others."""
    errors = check_scale(components, base.grade_boundaries)
    if errors:
        return errors
    wanted = base.total_possible
    given = sum(c['max'] for c in components if c.get('enabled', True) is not False)
    if given != wanted:
        return [f'The marks must add up to {wanted:g}, like the rest of the school. They add up to {given:g}.']
    return []


def check_scale(components, boundaries):
    """Plain-words errors for a scale a school wants to save; an empty list means it is fine.

    A grade letter is stored in two characters, so names are at most two characters.
    """
    errors = []
    if not isinstance(components, list) or not components:
        return ['Add at least one mark, such as the exam.']
    seen = set()
    total = 0
    for c in components:
        key = c.get('key') if isinstance(c, dict) else None
        if key not in COMPONENT_KEYS:
            errors.append('A mark must be CA 1, CA 2, Assignment or Exam.')
            continue
        if key in seen:
            errors.append(f'{key} is listed twice.')
        seen.add(key)
        maximum = c.get('max')
        if isinstance(maximum, bool) or not isinstance(maximum, (int, float)) or maximum < 0 or maximum > 1000:
            errors.append('Each maximum must be a number from 0 to 1000.')
            continue
        if c.get('enabled', True) is not False:
            total += maximum
            if maximum == 0:
                errors.append('A mark that is switched on needs a maximum above 0. Switch it off instead.')
        if not str(c.get('label') or '').strip():
            errors.append('Give every mark a name.')
    if not errors and total <= 0:
        errors.append('Switch on at least one mark.')
    if not isinstance(boundaries, list) or not boundaries:
        return errors + ['Add at least one grade.']
    names = set()
    for b in boundaries:
        name = str(b.get('name') or '').strip() if isinstance(b, dict) else ''
        pct = b.get('min_pct') if isinstance(b, dict) else None
        if not name or len(name) > 2:
            errors.append('Each grade needs a name of one or two characters, such as A or B2.')
        elif name.lower() in names:
            errors.append(f'The grade {name} is listed twice.')
        names.add(name.lower())
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or pct < 0 or pct > 100:
            errors.append('Each grade starts at a percentage from 0 to 100.')
    if not errors and not any(b['min_pct'] == 0 for b in boundaries):
        errors.append('The lowest grade must start at 0%, so every mark gets a grade.')
    return errors
