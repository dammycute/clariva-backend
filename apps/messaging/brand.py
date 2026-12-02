"""How every email looks. The colour, font and logo are in ONE place so they can be changed later
without touching a template. A school's own colour and logo are used on school mail when set."""
import re

from django.conf import settings

BRAND = {
    'name': 'Clarriva',
    'color': '#1A7A4A',            # buttons and the header bar
    'on_color': '#FFFFFF',         # text on that colour
    'ink': '#1B2A22',              # main text
    'muted': '#5B6B62',            # small print
    'page': '#F3F6F4',             # the page behind the card
    'card': '#FFFFFF',
    'line': '#DCE4DF',
    'font': "-apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif",
    'logo_url': '',                # not available yet: the header shows the name instead
}

_HEX = re.compile(r'^#[0-9a-fA-F]{6}$')


def brand_for(school=None):
    """The look for one message: Clarriva's, with the school's colour and logo on school mail."""
    look = {**BRAND, **(getattr(settings, 'EMAIL_BRAND', None) or {})}
    look['school_name'] = ''
    if school is not None:
        look['school_name'] = school.name
        if school.accent_color and _HEX.match(school.accent_color):
            look['color'] = school.accent_color
        if school.logo_url and school.logo_url.startswith('https://'):
            look['logo_url'] = school.logo_url
    return look
