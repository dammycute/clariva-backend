"""The USB results file: when a school cannot get online, the hub saves its results to a file that a school admin
uploads to Clarriva from any computer. It also guards against a laptop dying before it syncs.

- **Only Clarriva can open it.** Each hub has its own key pair, made by Clarriva; the hub holds only the public
  half. The file is locked (AES-256-GCM) with a key agreed (X25519 + HKDF) between a one-time key and that
  public key, so someone who finds the flash drive cannot read the answers.
- **It shows which hub made it.** The hub signs the file with its own pairing key (Ed25519). Clarriva checks the
  signature against the key it stored at pairing, and that the hub belongs to the admin's school.
- **It changes nothing twice.** It holds every finished attempt on the hub. Uploading goes through the same
  checks as a sync (results.py), so attempts Clarriva already has are simply "already there".
"""
import base64
import gzip
import json
import os

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.utils import timezone

FORMAT = 'clarriva-hub-results'
VERSION = 1
MAX_FILE_BYTES = 8 * 1024 * 1024
_RAW = serialization.Encoding.Raw


class FileError(Exception):
    """The file cannot be used. The message is fit to show a school admin."""


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _unb64(text) -> bytes:
    return base64.b64decode(str(text), validate=True)


def _file_key(shared: bytes, hub_id) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=f'clarriva-results-v1:{hub_id}'.encode()).derive(shared)


def _signed_part(header: dict) -> bytes:
    """Everything in the file except the signature, in a fixed order."""
    return json.dumps({k: v for k, v in header.items() if k != 'signature'}, sort_keys=True,
                      separators=(',', ':')).encode()


# ── Clarriva side ────────────────────────────────────────────────

def results_key(hub) -> str:
    """The hub's public results key, made the first time it is needed."""
    if not hub.results_public_key:
        private = X25519PrivateKey.generate()
        hub.results_private_key = _b64(private.private_bytes(_RAW, serialization.PrivateFormat.Raw,
                                                             serialization.NoEncryption()))
        hub.results_public_key = _b64(private.public_key().public_bytes(_RAW, serialization.PublicFormat.Raw))
        hub.save(update_fields=['results_private_key', 'results_public_key'])
    return hub.results_public_key


def open_file(text, school):
    """(hub, records, made_at, log entries) from an uploaded file, for a hub of this school. Raises FileError."""
    from .models import Hub

    if not isinstance(text, str) or len(text) > MAX_FILE_BYTES:
        raise FileError('This is not a results file from an exam hub, or it is too large.')
    try:
        header = json.loads(text)
    except ValueError:
        raise FileError('This is not a results file from an exam hub.')
    if not isinstance(header, dict) or header.get('format') != FORMAT:
        raise FileError('This is not a results file from an exam hub.')
    if header.get('version') != VERSION:
        raise FileError('This results file was made by a newer hub app. Update Clarriva, then try again.')
    hub = Hub.objects.filter(pk=header.get('hub_id'), school=school).exclude(public_key='').first() \
        if _uuid(header.get('hub_id')) else None
    if hub is None:
        raise FileError('This file comes from an exam hub that is not one of this school’s hubs.')
    try:
        Ed25519PublicKey.from_public_bytes(_unb64(hub.public_key)).verify(_unb64(header['signature']),
                                                                          _signed_part(header))
    except (InvalidSignature, ValueError, TypeError, KeyError):
        raise FileError('This file was changed after the hub made it, so it cannot be used.')
    if not hub.results_private_key or header.get('locked_to') != hub.results_public_key:
        raise FileError('This file is locked to a key Clarriva no longer has for this hub.')
    try:
        private = X25519PrivateKey.from_private_bytes(_unb64(hub.results_private_key))
        shared = private.exchange(X25519PublicKey.from_public_bytes(_unb64(header['one_time_key'])))
        body = AESGCM(_file_key(shared, hub.pk)).decrypt(_unb64(header['nonce']), _unb64(header['ciphertext']),
                                                         f'{FORMAT}:{hub.pk}'.encode())
        content = json.loads(gzip.decompress(body))
    except (InvalidTag, ValueError, TypeError, KeyError, OSError):
        raise FileError('This file could not be opened. It may be damaged; save it again on the hub.')
    records = content.get('results')
    if not isinstance(records, list):
        raise FileError('This file could not be opened. It may be damaged; save it again on the hub.')
    log = content.get('log')
    return hub, records, header.get('made_at'), log if isinstance(log, list) else []


def _uuid(value) -> bool:
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


# ── Hub side ─────────────────────────────────────────────────────

def make_file():
    """(file name, file text, attempts) holding every finished attempt on this hub. Raises FileError."""
    from apps.exams.cbt import close_overdue_sessions
    from apps.exams.models import ExamSession
    from .local import current_packs
    from .models import HubIdentity
    from .outbox import attempt_record

    me = HubIdentity.objects.first()
    if me is None:
        raise FileError('This hub is not paired with a school, so it cannot make a results file.')
    if not me.results_public_key:
        raise FileError('This hub has not received its results key yet. Sync once while online, then try again.')
    close_overdue_sessions()
    sessions = (ExamSession.objects.filter(status='submitted', exam_id__in=current_packs().values('exam_id'))
                .prefetch_related('saved_answers').order_by('submitted_at'))
    records = [attempt_record(s) for s in sessions]
    now = timezone.now()
    from .chain import entries
    body = gzip.compress(json.dumps({'hub_time': now.isoformat(), 'results': records,
                                     'log': entries()}).encode())

    one_time = X25519PrivateKey.generate()
    shared = one_time.exchange(X25519PublicKey.from_public_bytes(_unb64(me.results_public_key)))
    nonce = os.urandom(12)
    ciphertext = AESGCM(_file_key(shared, me.hub_id)).encrypt(nonce, body, f'{FORMAT}:{me.hub_id}'.encode())
    header = {
        'format': FORMAT, 'version': VERSION, 'hub_id': str(me.hub_id), 'school': me.school_name,
        'made_at': now.isoformat(), 'attempts': len(records), 'locked_to': me.results_public_key,
        'one_time_key': _b64(one_time.public_key().public_bytes(_RAW, serialization.PublicFormat.Raw)),
        'nonce': _b64(nonce), 'ciphertext': _b64(ciphertext),
    }
    signer = Ed25519PrivateKey.from_private_bytes(_unb64(me.private_key))
    header['signature'] = _b64(signer.sign(_signed_part(header)))
    name = f'clarriva-results-{timezone.localtime(now).strftime("%Y%m%d-%H%M")}.json'
    return name, json.dumps(header), len(records)
