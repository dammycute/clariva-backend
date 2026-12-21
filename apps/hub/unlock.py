"""The two-code unlock.

Cloud side: each offline exam has two codes, one for the principal and one for the teacher the school picked
for that exam. The pack key is locked (AES-GCM) with a key derived (scrypt) from both codes together, and that
locked key travels with the pack. Neither code alone, nor the laptop's files, can open the exam.

Hub side: when both codes are typed, inside the exam's time window, the pack key is rebuilt, the pack is
opened and loaded (students, PINs, questions without answer keys, pictures), and the unlock is logged with both
names. Five wrong tries from one device block that device's unlock for 15 minutes (the device is its network
address, so one student guessing never locks out the exam teacher).

Two codes of 8 characters from a 31-character alphabet are about 79 bits together, so guessing them from a
copied laptop is out of reach even with a fast computer.
"""
import base64
import hashlib
import os
import secrets
from datetime import timedelta

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .signing import CODE_ALPHABET, clean_code

CODE_LENGTH = 8
EARLY_MINUTES = 30            # an exam can be opened this long before its start time
MAX_TRIES = 5
BLOCK_MINUTES = 15


class UnlockError(Exception):
    """The exam was not opened. The message is fit to show the people at the laptop."""

    def __init__(self, message, code=''):
        super().__init__(message)
        self.code = code


def new_code() -> str:
    raw = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return f'{raw[:4]}-{raw[4:]}'


def _kek(principal_code: str, officer_code: str, salt_b64: str) -> bytes:
    text = f'{clean_code(principal_code)}|{clean_code(officer_code)}'.encode()
    return Scrypt(salt=base64.b64decode(salt_b64), length=32, n=2 ** 15, r=8, p=1).derive(text)


def _aad(exam_id, version) -> bytes:
    return f'clarriva-unlock:{exam_id}:{version}'.encode()


# ── Cloud side ───────────────────────────────────────────────────

def principal_holders(school):
    """Who holds the principal's code: the school's principals, or its admins when it has no principal."""
    from apps.accounts.models import User
    staff = User.objects.filter(school=school, is_active=True)
    return list(staff.filter(role='principal')) or list(staff.filter(role='school_admin'))


@transaction.atomic
def set_officer(exam, officer):
    """Pick the exam's teacher. A new teacher gets a new code; the principal's code is made the first time."""
    from .models import ExamUnlockCodes
    codes = ExamUnlockCodes.objects.select_for_update().filter(exam=exam).first()
    if codes and codes.officer_id == officer.pk:
        return codes
    salt = base64.b64encode(os.urandom(16)).decode()
    if codes is None:
        return ExamUnlockCodes.objects.create(exam=exam, officer=officer, principal_code=new_code(),
                                              officer_code=new_code(), salt=salt)
    codes.officer, codes.officer_code, codes.salt = officer, new_code(), salt
    codes.save()
    return codes


def unlock_listing(exam):
    """What the pack says about its unlock (part of the version): who holds the codes. Nothing secret."""
    codes = getattr(exam, 'hub_codes', None)
    if codes is None or codes.officer is None:
        return None
    principals = ', '.join(u.get_full_name() or u.username for u in principal_holders(exam.school)) or 'Principal'
    return {'salt': codes.salt, 'principal_name': principals,
            'officer_name': codes.officer.get_full_name() or codes.officer.username}


def wrap_key(pack, exam):
    """The pack key locked with the two codes, to travel with the pack. None until a teacher is picked."""
    listing = unlock_listing(exam)
    if listing is None:
        return None
    codes = exam.hub_codes
    nonce = os.urandom(12)
    wrapped = AESGCM(_kek(codes.principal_code, codes.officer_code, codes.salt)).encrypt(
        nonce, base64.b64decode(pack.key), _aad(pack.exam_id, pack.version))
    return {**listing, 'nonce': base64.b64encode(nonce).decode(), 'wrapped': base64.b64encode(wrapped).decode()}


# ── Hub side ─────────────────────────────────────────────────────

def _check_window(pack, now):
    if pack.start_time and now < pack.start_time - timedelta(minutes=EARLY_MINUTES):
        opens = timezone.localtime(pack.start_time - timedelta(minutes=EARLY_MINUTES)).strftime('%d %b %H:%M')
        raise UnlockError(f'This exam can be opened from {opens}, 30 minutes before it starts.')
    if pack.end_time and now >= pack.end_time:
        raise UnlockError('This exam has ended. It can no longer be opened.')


def unlock_exam(exam_id, principal_code, officer_code, now=None, clock_ok=False, device=''):
    """Open one exam on the hub with both codes. Returns the HubPack.

    Calling it again on an open exam checks the codes again (with the same wrong-try limit) and changes nothing:
    that is how the exam teacher gets back into the invigilator screen. `device` is who is asking (their network
    address); wrong tries are counted for each device apart."""
    from .agent import clock_problem
    from .chain import record
    from .local import import_pack
    from .models import HubPack, HubUnlockLog, HubUnlockTry
    from .packs import PackError, open_pack

    now = now or timezone.now()
    with transaction.atomic():
        pack = HubPack.objects.select_for_update().filter(exam_id=exam_id).first()
        if pack is None:
            raise UnlockError('This exam is not on the hub. Sync the hub first.')
        device = device[:64]
        tries, _ = HubUnlockTry.objects.select_for_update().get_or_create(exam_id=pack.exam_id, device=device)
        if tries.blocked_until and now < tries.blocked_until:
            raise UnlockError('Too many wrong codes. Wait 15 minutes, then try again.')
        if not pack.unlock_wrapped:
            raise UnlockError('No teacher has been picked for this exam yet, so it has no codes. '
                              'Pick one in Clarriva, then sync the hub.')
        clock = None if pack.unlocked_at else clock_problem()
        if clock and not clock_ok:
            raise UnlockError(clock[1] + ' If you have just set it, choose Open anyway.', code='clock_off')
        if not pack.unlocked_at:          # once open, the codes still let the exam teacher back in, any time
            _check_window(pack, now)
        try:
            key = AESGCM(_kek(principal_code, officer_code, pack.unlock_salt)).decrypt(
                base64.b64decode(pack.unlock_nonce), base64.b64decode(pack.unlock_wrapped),
                _aad(pack.exam_id, pack.version))
        except (InvalidTag, ValueError):
            tries.failed += 1
            if tries.failed >= MAX_TRIES:
                tries.failed = 0
                tries.blocked_until = now + timedelta(minutes=BLOCK_MINUTES)
            tries.save(update_fields=['failed', 'blocked_until'])         # kept: the error is raised outside
            wrong = UnlockError('The codes are wrong. Check both codes and try again.')
        else:
            wrong = None
    if wrong:
        record('wrong_codes', exam_id=pack.exam_id)
        raise wrong
    HubUnlockTry.objects.filter(exam_id=pack.exam_id, device=device).update(failed=0, blocked_until=None)
    if pack.unlocked_at:
        record('invigilator_in', exam_id=pack.exam_id)
        return pack

    with transaction.atomic():
        pack = HubPack.objects.select_for_update().get(pk=pack.pk)
        if pack.unlocked_at:
            return pack
        try:
            body = open_pack(base64.b64encode(key).decode(), str(pack.exam_id), pack.version, pack.nonce,
                             pack.ciphertext)
        except PackError as exc:
            raise UnlockError(str(exc))
        import_pack(body)
        pack.unlocked_at = now
        pack.save(update_fields=['unlocked_at'])
        HubUnlockLog.objects.create(exam_id=pack.exam_id, version=pack.version,
                                    principal_name=pack.principal_name, officer_name=pack.officer_name)
    if clock:
        record('clock_override', exam_id=pack.exam_id, skew_seconds=clock[0])
    record('exam_opened', exam_id=pack.exam_id, version=pack.version, principal=pack.principal_name,
           teacher=pack.officer_name)
    return pack


def media_dir():
    return getattr(settings, 'HUB_MEDIA_DIR', None) or (settings.BASE_DIR / 'hub-media')


def save_picture(data_b64: str, kind: str) -> str:
    """Keep one pack picture on the laptop; returns the address the exam page uses."""
    raw = base64.b64decode(data_b64)
    ext = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp',
           'image/svg+xml': '.svg'}.get((kind or '').split(';')[0].strip(), '.img')
    name = hashlib.sha256(raw).hexdigest()[:32] + ext
    folder = media_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        path.write_bytes(raw)
    return f'/hub-media/{name}'
