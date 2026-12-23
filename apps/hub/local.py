"""Hub side: the students of an opened pack, and signing in with a password or the backup PIN.

Students and their password and PIN hashes are only in the locked pack, so they reach the hub's database when the pack is
opened at unlock time (milestone 4). Until then nobody can sign in on the hub for that exam.

Local accounts keep the cloud's ids, so answers sent back at sync belong to the right students.
"""
import re
from datetime import timedelta

from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.utils import timezone

from .models import HubIdentity, HubPack, HubPin, HubPinReplaced
from .unlock import EARLY_MINUTES


PASSWORD_GRACE = timedelta(days=1)          # more time can still be given shortly after an exam's end


def no_pin_key(exam) -> str:
    """Stands for "had no PIN" in HubPinReplaced, for one term. `exam` is a pack's exam listing."""
    return f'none:{exam.get("term") or ""}:{exam.get("academic_year") or ""}'


def current_packs():
    """The packs of the school this laptop is paired with. A laptop unpaired from one school and paired with another
    keeps the first school's opened exams and results on disk, but must not show them or send them to the new one."""
    from apps.exams.models import Exam

    me = HubIdentity.objects.first()
    if me is None:
        return HubPack.objects.all()
    # An unopened pack has no Exam row yet; the next sync removes it if the new school does not list it.
    return HubPack.objects.exclude(exam_id__in=Exam.objects.exclude(school_id=me.school_id).values('pk'))


def purge_old_logins():
    """Wipe the password copies of exams that are over or no longer on this hub, and the locked packs of exams
    that are over (they hold the same hashes)."""
    old = HubPack.objects.filter(end_time__lt=timezone.now() - PASSWORD_GRACE)
    live = HubPack.objects.exclude(pk__in=old).values_list('exam_id', flat=True)
    HubPin.objects.exclude(exam_id__in=list(live)).exclude(password_hash='').update(password_hash='')
    # An unopened pack also forgets its hash, so a sync fetches it again if the exam is moved to a later date.
    old.filter(unlocked_at__isnull=True).exclude(ciphertext='').update(content_hash='')
    old.exclude(ciphertext='').update(ciphertext='')


@transaction.atomic
def import_roster(body):
    """Make or update the hub's school, classes, students and PINs from an opened pack."""
    from apps.accounts.models import User
    from apps.classes.models import Class
    from apps.schools.models import School
    from apps.students.models import StudentProfile

    me = HubIdentity.objects.first()
    school_id = body['school_id']
    school, _ = School.objects.get_or_create(pk=school_id, defaults={
        'name': me.school_name if me else 'School', 'subdomain': f'hub-{str(school_id)[:8]}'})
    exam_id = body['exam']['id']
    keep = []
    for row in body['students']:
        cls = None
        if row.get('class'):
            cls = Class.objects.filter(school=school, name=row['class']).first() or \
                Class.objects.create(school=school, name=row['class'])
        user = User.objects.filter(pk=row['id']).first()
        if user is None:
            user = User(pk=row['id'], username=f'hub-{row["id"]}', role='student', school=school)
            user.set_unusable_password()
        user.first_name, user.last_name, user.is_active = row['first_name'], row['last_name'], True
        user.save()
        StudentProfile.objects.update_or_create(user=user, defaults={
            'school': school, 'admission_no': row['admission_no'] or None, 'class_group': cls,
            'student_status': 'active'})
        pin_hash, password_hash = row.get('pin_hash') or '', row.get('password_hash') or ''
        replaced = HubPinReplaced.objects.filter(student_id=user.pk,
                                                 old_hash=pin_hash or no_pin_key(body['exam'])).first()
        if replaced:
            pin_hash = replaced.new_hash
        if pin_hash or password_hash:
            HubPin.objects.update_or_create(exam_id=exam_id, student_id=user.pk,
                                            defaults={'pin_hash': pin_hash, 'password_hash': password_hash})
            keep.append(user.pk)
    HubPin.objects.filter(exam_id=exam_id).exclude(student_id__in=keep).delete()
    return len(keep)


@transaction.atomic
def import_pack(body):
    """Load an opened pack: its students and PINs, then the exam and its questions (with no answer keys) and
    pictures. Results on the hub stay held: the cloud marks the answers at sync."""
    from apps.classes.models import Class
    from apps.exams.models import Exam, Question, Subject
    from .unlock import save_picture

    import_roster(body)
    info = body['exam']
    school_id = body['school_id']
    subject = None
    if info.get('subject'):
        subject = Subject.objects.filter(school_id=school_id, name=info['subject']).first() or \
            Subject.objects.create(school_id=school_id, name=info['subject'], grading_mode='manual')
    exam, _ = Exam.objects.update_or_create(pk=info['id'], defaults={
        'school_id': school_id, 'title': info['title'], 'subject': subject, 'duration_mins': info['duration_mins'],
        'pass_mark': info['pass_mark'], 'instructions': info.get('instructions') or '',
        'start_time': info.get('start_time'), 'end_time': info.get('end_time'), 'status': 'published',
        'shuffle_questions': info['shuffle_questions'], 'shuffle_options': info['shuffle_options'],
        'time_limit_enforced': info['time_limit_enforced'], 'format': info.get('format') or 'standard',
        'calculator': info.get('calculator', False), 'term': info.get('term') or None,
        'academic_year': info.get('academic_year') or None, 'component': info.get('component') or None,
        # Held on the hub: no key is here to mark with, and no score is ever shown on the laptop.
        'release_mode': 'manual', 'results_released': False, 'show_explanations': False,
    })
    class_names = {row['class'] for row in body['students'] if row.get('class')}
    exam.classes.set(Class.objects.filter(school_id=school_id, name__in=class_names))

    pictures = body.get('pictures') or {}
    local_urls = {url: save_picture(p['data'], p.get('type', '')) for url, p in pictures.items()}
    keep = []
    for q in body['questions']:
        Question.objects.update_or_create(pk=q['id'], defaults={
            'school_id': school_id, 'exam': exam, 'body': q['body'], 'question_type': q['question_type'],
            'options': q['options'], 'image_url': local_urls.get(q.get('image_url'), q.get('image_url')),
            'mark': q['mark'], 'order': q['order'], 'section': q.get('section') or '', 'topic': q.get('topic'),
            'difficulty': q.get('difficulty') or 'medium', 'correct_answer': '', 'accepted_answers': None,
            'explanation': '',
        })
        keep.append(q['id'])
    Question.objects.filter(exam=exam).exclude(pk__in=keep).delete()
    return exam


_DUMMY = []


def _dummy_hash():
    if not _DUMMY:
        from apps.accounts.hashing import hash_generated
        _DUMMY.append(hash_generated('not-a-pin'))
    return _DUMMY[0]


def _which_exam(student, exam_ids):
    """The exam a term PIN opens right now: one being written; else, of those not handed in or closed, the one that
    started last; else the next to start; else (everything done) the last one handed in."""
    from apps.exams.models import Exam, ExamSession
    now = timezone.now()
    sessions = {str(s.exam_id): s for s in ExamSession.objects.filter(student_id=student.pk, exam_id__in=exam_ids)}
    for exam_id, session in sessions.items():
        if session.status == 'active' and not session.submitted_at:
            return exam_id
    exams = {str(e.pk): e for e in Exam.objects.filter(pk__in=exam_ids)}
    todo = [i for i in exam_ids
            if not (sessions.get(i) and sessions[i].submitted_at) and not (i in exams and exams[i].status == 'closed')]
    if not todo:
        done = sorted((s.submitted_at, i) for i, s in sessions.items() if s.submitted_at)
        return done[-1][1] if done else exam_ids[0]

    def start(exam_id):
        return exams[exam_id].start_time if exam_id in exams else None
    begun = [i for i in todo if not start(i) or start(i) <= now + timedelta(minutes=EARLY_MINUTES)]
    if begun:
        return max(begun, key=lambda i: start(i).timestamp() if start(i) else 0)
    return min(todo, key=start)


def hub_sign_in(admission_no: str, secret: str):
    """(student, exam_id) for a right admission number and password (or backup PIN) with an exam that is not over,
    else None.

    A login covers many exams, so which one it opens is picked here. A wrong number still costs a hash check, like a
    wrong password, so the answer never shows which was wrong.
    """
    from apps.accounts.models import User
    admission_no, secret = (admission_no or '').strip(), secret or ''
    # Six digits is a PIN; passwords are at least eight characters and never only digits.
    is_pin = bool(re.fullmatch(r'\s*[0-9]{6}\s*', secret))
    if is_pin:
        secret = secret.strip()
    purge_old_logins()
    found = User.objects.filter(role='student', is_active=True,
                                student_profile__admission_no__in=[admission_no, admission_no.upper()])
    me = HubIdentity.objects.first()
    if me:                          # two schools on one laptop may use the same admission number
        found = found.filter(school_id=me.school_id)
    students = list(found[:2])
    student = students[0] if len(students) == 1 else None
    over = set(HubPack.objects.filter(end_time__lt=timezone.now()).values_list('exam_id', flat=True))
    rows = list(HubPin.objects.filter(student_id=student.pk)) if student else []
    hashes = [(r, r.pin_hash if is_pin else r.password_hash) for r in rows]
    checked = {}                                            # the same hash is on many rows: check it once
    for _, hashed in hashes:
        if hashed and hashed not in checked:
            checked[hashed] = check_password(secret, hashed)
    if not checked:
        check_password(secret, _dummy_hash())               # a full hash check even when nobody matches
    matching = [str(r.exam_id) for r, hashed in hashes if checked.get(hashed) and r.exam_id not in over]
    if not matching:
        return None
    found = _which_exam(student, matching)
    from .chain import record
    record('signed_in', exam_id=found, student_id=student.pk)
    return student, found
