"""One format for phone numbers (+234...), and a keyed fingerprint to find them by.

A phone is stored encrypted, so it cannot be searched. The fingerprint (`hash_value`) is useless
without the server's key and lets us find "the account with this verified number"."""
import re

from apps.base.encryption import hash_value


def normalize_phone(raw):
    """'+2348031234567' from 0803 123 4567, 8031234567 or +234 803 123 4567. None if it is not a
    Nigerian mobile number (landlines cannot get a text)."""
    digits = re.sub(r'\D', '', str(raw or ''))
    if len(digits) == 13 and digits.startswith('234'):
        pass
    elif len(digits) == 11 and digits.startswith('0'):
        digits = '234' + digits[1:]
    elif len(digits) == 10 and digits[0] in '789':
        digits = '234' + digits
    else:
        return None
    return '+' + digits if digits[3] in '789' else None


def phone_fingerprint(e164):
    return hash_value(e164) if e164 else ''


def mask_phone(e164):
    """+234803***4567, enough to recognise and not enough to use."""
    return f'{e164[:7]}***{e164[-4:]}' if e164 and len(e164) >= 12 else '***'
