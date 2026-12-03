"""Hashing for passwords the system makes up (students and parents).

A password a person chooses is hashed with Django's full number of rounds (1,000,000). A generated one is 8 random
letters and digits (about 47 bits), so it is hashed with fewer (``GENERATED_PASSWORD_ITERATIONS``, 200,000 by
default): five times quicker to make, and guessing it still means trying huge numbers of passwords against a stolen
copy of the database, one account at a time. A hash with any round count still checks, and it is replaced with a
full-strength one when the person chooses their own password.

shortcut: this is weaker than the full rounds if the database is stolen. Raise the setting if generated passwords
ever get shorter or simpler, or if the server is fast enough that it no longer matters.
"""
import os
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.contrib.auth.hashers import PBKDF2PasswordHasher


def hash_generated(raw):
    """The stored form of a generated password."""
    hasher = PBKDF2PasswordHasher()
    return hasher.encode(raw, hasher.salt(), iterations=settings.GENERATED_PASSWORD_ITERATIONS)


def hash_many(passwords):
    """Hash a list of passwords at the same time. The hashing runs outside Python's lock, so threads use every
    processor core; the answers keep the order of the list."""
    passwords = list(passwords)
    if len(passwords) < 4:
        return [hash_generated(p) for p in passwords]
    with ThreadPoolExecutor(max_workers=min(len(passwords), os.cpu_count() or 2, 8)) as pool:
        return list(pool.map(hash_generated, passwords))
