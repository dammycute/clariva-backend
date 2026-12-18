"""Tutorial centres (JAMB / WAEC): a school account with its own type. See TUTORIAL_CENTRES_PLAN.md."""
import re

# The value saved in School.school_type when a centre signs up.
TUTORIAL_CENTRE = 'Tutorial centre'


def is_centre_type(school_type) -> bool:
    """True only for the exact centre type (capitals, spaces, '_' and '-' ignored, so "tutorial_centre" counts).
    The type decides the price, so a type that merely mentions 'tutorial', such as "Secondary and tutorial", is a
    school, not a centre."""
    return re.sub(r'[\s_-]+', ' ', school_type or '').strip().lower() == TUTORIAL_CENTRE.lower()


def is_centre(school):
    """True for a tutorial centre."""
    return bool(school) and is_centre_type(school.school_type)
