"""Tutorial centres (JAMB / WAEC): a school account with its own type. See TUTORIAL_CENTRES_PLAN.md."""

# The value saved in School.school_type when a centre signs up.
TUTORIAL_CENTRE = 'Tutorial centre'


def is_centre(school):
    """True for a tutorial centre. The type is free text, so any type that mentions 'tutorial' counts."""
    return bool(school) and 'tutorial' in (school.school_type or '').lower()
