"""Pairing codes and signed hub requests.

A hub signs each request to the cloud with its own Ed25519 key. The signed text is the method, the path (with
its query), a timestamp, a random nonce and the SHA-256 of the body, one per line. The cloud checks the
signature with the public key it stored at pairing, refuses a timestamp more than MAX_SKEW_SECONDS away, and
refuses a nonce it has already seen, so a copied request cannot be sent again.
"""
import base64
import hashlib
import secrets
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from apps.base.encryption import hash_value

MAX_SKEW_SECONDS = 300
# Letters and digits that cannot be misread for each other on a laptop screen (no 0/O, 1/I/L).
CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
CODE_LENGTH = 10                                      # about 50 bits, and single use with an expiry
PAIRING_HOURS = 24

H_ID, H_TIME, H_NONCE, H_SIG = 'X-Hub-Id', 'X-Hub-Timestamp', 'X-Hub-Nonce', 'X-Hub-Signature'


# ── Pairing codes ────────────────────────────────────────────────

def new_pairing_code() -> str:
    raw = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return f'{raw[:5]}-{raw[5:]}'


def clean_code(code: str) -> str:
    """What the person typed, without spaces, dashes or case."""
    return ''.join(ch for ch in (code or '').upper() if ch.isalnum())


def code_hash(code: str) -> str:
    return hash_value(clean_code(code))


# ── Keys ─────────────────────────────────────────────────────────

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def new_key_pair():
    """(private, public), each base64 of the 32 raw bytes."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return _b64(private), _b64(public)


def valid_public_key(public: str) -> bool:
    try:
        raw = base64.b64decode(public or '', validate=True)
        Ed25519PublicKey.from_public_bytes(raw)
        return len(raw) == 32
    except (ValueError, TypeError):
        return False


# ── Signatures ───────────────────────────────────────────────────

def signed_text(method: str, path: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    digest = hashlib.sha256(body or b'').hexdigest()
    return '\n'.join([method.upper(), path, timestamp, nonce, digest]).encode()


def sign_headers(hub_id, private: str, method: str, path: str, body: bytes = b'', now=None) -> dict:
    """The headers that make one request from this hub."""
    timestamp = str(int(now if now is not None else time.time()))
    nonce = secrets.token_hex(16)
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private))
    signature = key.sign(signed_text(method, path, timestamp, nonce, body))
    return {H_ID: str(hub_id), H_TIME: timestamp, H_NONCE: nonce, H_SIG: _b64(signature)}


def signature_ok(public: str, signature: str, method: str, path: str, timestamp: str, nonce: str,
                 body: bytes) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public))
        key.verify(base64.b64decode(signature, validate=True), signed_text(method, path, timestamp, nonce, body))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False
