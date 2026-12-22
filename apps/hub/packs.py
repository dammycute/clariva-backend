"""Exam packs: one exam, ready to sit on a hub with no internet.

A pack holds the exam's settings, its questions WITHOUT answer keys or explanations (the cloud marks the answers
when the hub syncs), the questions' pictures, and the students allowed to sit it. It never holds parent contacts,
fees, grades or anything else.

The pack is compressed and locked with AES-256-GCM under a random key made for that version. The hub stores it
locked; the key is released only at unlock time (milestone 4), so copying the laptop's files gives nothing readable.

Cloud side builds (`build_manifest`, `locked_pack`); hub side opens (`open_pack`).
"""
import base64
import gzip
import hashlib
import ipaddress
import json
import os
import socket
from urllib.parse import urlparse

import requests
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .unlock import unlock_listing, wrap_key

FORMAT = 1
# The hub engine version a pack needs. Raise it when a pack uses something older hubs cannot run.
ENGINE_VERSION = 2          # 2: opened with the exam teacher's code alone; one PIN per term
PICTURE_MAX_BYTES = 5 * 1024 * 1024
PICTURE_TIMEOUT = 20


class PackError(Exception):
    """The pack cannot be built or opened. The message is fit to show the school."""


# ── What goes in ─────────────────────────────────────────────────

def exams_for_hub(school):
    """Exams a hub should hold: published, not already over, and in one of the school's offline batches."""
    from apps.exams.models import Exam
    from .pins import offline_filter
    now = timezone.now()
    return (offline_filter(Exam.objects.filter(school=school, status='published'))
            .filter(Q(end_time__isnull=True) | Q(end_time__gt=now))
            .select_related('subject').prefetch_related('classes').order_by('start_time', 'title'))


def _iso(value):
    return value.isoformat() if value else None


def eligible_students(exam):
    """Active students who may sit this exam, by name."""
    from apps.accounts.models import User
    from apps.exams.cbt import student_may_sit
    students = (User.objects.filter(school_id=exam.school_id, role='student', is_active=True,
                                    student_profile__student_status='active')
                .select_related('student_profile', 'student_profile__class_group')
                .order_by('student_profile__class_group__name', 'last_name', 'first_name', 'pk'))
    return [user for user in students if student_may_sit(exam, user)]


def _students(exam):
    from .pins import term_pins
    pins = dict(term_pins(exam).values_list('student_id', 'pin_hash'))
    rows = []
    for user in eligible_students(exam):
        profile = user.student_profile
        rows.append({'id': str(user.pk), 'first_name': user.first_name, 'last_name': user.last_name,
                     'admission_no': profile.admission_no or '',
                     'class': profile.class_group.name if profile.class_group else '',
                     # The hub checks sign-ins with these: the student's password hash (never the password), and the
                     # backup PIN if one was made. A changed password makes a new pack version.
                     'password_hash': user.password if user.has_usable_password() else '',
                     'pin_hash': pins.get(user.pk, '')})
    return rows


def build_manifest(exam):
    """Everything in the pack except the pictures' bytes. Its hash decides the version."""
    from apps.exams.models import Question
    questions = [{
        'id': str(q.id), 'body': q.body, 'question_type': q.question_type, 'options': q.options,
        'image_url': q.image_url, 'mark': q.mark, 'order': q.order, 'section': q.section, 'topic': q.topic,
        'difficulty': q.difficulty,
        # Never: correct_answer, accepted_answers, explanation.
    } for q in Question.objects.filter(exam=exam).order_by('order', 'created_at', 'pk')]
    return {
        'format': FORMAT,
        'min_engine': ENGINE_VERSION,
        'school_id': str(exam.school_id),
        'exam': {
            'id': str(exam.id), 'title': exam.title, 'subject': exam.subject.name if exam.subject else '',
            'duration_mins': exam.duration_mins, 'pass_mark': exam.pass_mark, 'instructions': exam.instructions or '',
            'start_time': _iso(exam.start_time), 'end_time': _iso(exam.end_time),
            'shuffle_questions': exam.shuffle_questions, 'shuffle_options': exam.shuffle_options,
            'time_limit_enforced': exam.time_limit_enforced, 'format': exam.format, 'calculator': exam.calculator,
            'term': exam.term or '', 'academic_year': exam.academic_year or '', 'component': exam.component or '',
        },
        'questions': questions,
        'students': _students(exam),
        # Who holds the code, and the salt that changes with it; so a new code makes a new version.
        'unlock': unlock_listing(exam),
    }


def content_hash(manifest) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def current_pack(exam, manifest=None):
    """The pack row for what the exam holds now: the latest one, or a new version if anything changed."""
    from .models import ExamPack
    manifest = manifest or build_manifest(exam)
    digest = content_hash(manifest)
    latest = ExamPack.objects.filter(exam=exam).order_by('-version').first()
    if latest and latest.content_hash == digest:
        return latest, manifest
    key = base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()
    try:
        with transaction.atomic():
            pack = ExamPack.objects.create(exam=exam, version=(latest.version + 1) if latest else 1,
                                           content_hash=digest, key=key)
    except IntegrityError:                       # two hubs asked at the same moment: use the one just made
        pack = ExamPack.objects.filter(exam=exam).order_by('-version').first()
    return pack, manifest


def _public_address(url) -> bool:
    """Teachers may paste any picture link, so the server only fetches from public internet addresses:
    never this machine, the private network or the cloud's own metadata address."""
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    return all(ipaddress.ip_address(info[4][0].split('%')[0]).is_global for info in infos)


def fetch_pictures(manifest):
    """The questions' pictures, so the hub never needs the internet for them. {url: base64}.

    Pictures kept on the site itself (/practice/...) ship with the hub's pages and are not fetched.
    """
    pictures = {}
    for url in sorted({q['image_url'] for q in manifest['questions'] if q.get('image_url')}):
        if url.startswith('/'):
            continue
        if not _public_address(url):
            raise PackError(f'A question picture is not at a public web address ({url}). Fix or remove it, then sync again.')
        try:
            response = requests.get(url, timeout=PICTURE_TIMEOUT, stream=True, allow_redirects=False)
            response.raise_for_status()
            if response.is_redirect:
                raise requests.RequestException('redirect')
            data = response.raw.read(PICTURE_MAX_BYTES + 1, decode_content=True)
        except requests.RequestException:
            raise PackError(f'A question picture could not be fetched ({url}). Fix or remove it, then sync again.')
        if len(data) > PICTURE_MAX_BYTES:
            raise PackError(f'A question picture is larger than 5 MB ({url}).')
        pictures[url] = {'type': response.headers.get('Content-Type', ''), 'data': base64.b64encode(data).decode()}
    return pictures


def _aad(exam_id, version) -> bytes:
    return f'clarriva-pack:{exam_id}:{version}'.encode()


def locked_pack(pack, manifest):
    """The pack as it travels: the readable listing plus the locked body."""
    body = {**manifest, 'version': pack.version, 'pictures': fetch_pictures(manifest)}
    nonce = os.urandom(12)
    sealed = AESGCM(base64.b64decode(pack.key)).encrypt(
        nonce, gzip.compress(json.dumps(body, separators=(',', ':')).encode()), _aad(pack.exam_id, pack.version))
    exam = manifest['exam']
    return {
        'exam_id': exam['id'], 'version': pack.version, 'content_hash': pack.content_hash,
        'min_engine': manifest['min_engine'], 'title': exam['title'], 'duration_mins': exam['duration_mins'],
        'start_time': exam['start_time'], 'end_time': exam['end_time'],
        'nonce': base64.b64encode(nonce).decode(), 'ciphertext': base64.b64encode(sealed).decode(),
        # The pack key, locked with the exam teacher's code. None until a teacher is picked.
        'unlock': wrap_key(pack, pack.exam),
    }


def open_pack(key_b64, exam_id, version, nonce_b64, ciphertext_b64):
    """Unlock a pack with its key (hub side, at unlock time). Refuses a wrong key or a changed file."""
    try:
        plain = AESGCM(base64.b64decode(key_b64)).decrypt(
            base64.b64decode(nonce_b64), base64.b64decode(ciphertext_b64), _aad(exam_id, version))
    except (InvalidTag, ValueError):
        raise PackError('This exam pack cannot be opened: the code is wrong or the file was changed.')
    return json.loads(gzip.decompress(plain))


def school_may_download(school) -> bool:
    """Packs are where payment is checked for hubs: the hub itself has no billing records."""
    if not getattr(settings, 'BILLING_ENFORCE', False):
        return True
    from apps.billing.services import billing_state, grace_days, school_billing
    info = school_billing(school.pk)
    return billing_state(info.get('access_until'), grace=grace_days(info)) in ('active', 'grace')
