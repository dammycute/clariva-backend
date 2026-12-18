"""Hub side: the students of an opened pack, and signing in with an exam PIN.

Students and their PIN hashes are only in the locked pack, so they reach the hub's database when the pack is
opened at unlock time (milestone 4). Until then nobody can sign in on the hub for that exam.

Local accounts keep the cloud's ids, so answers sent back at sync belong to the right students.
"""
from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.utils import timezone

from .models import HubIdentity, HubPack, HubPin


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
        if row.get('pin_hash'):
            HubPin.objects.update_or_create(exam_id=exam_id, student_id=user.pk,
                                            defaults={'pin_hash': row['pin_hash']})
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


def pin_sign_in(admission_no: str, pin: str):
    """(student, exam_id) for a right admission number and PIN of an exam that is not over, else None.

    Every check costs the same whether the number exists or not, so the answer never shows which was wrong.
    """
    from apps.accounts.models import User
    admission_no, pin = (admission_no or '').strip(), (pin or '').strip()
    students = list(User.objects.filter(role='student', is_active=True,
                                        student_profile__admission_no__in=[admission_no, admission_no.upper()])[:2])
    student = students[0] if len(students) == 1 else None
    now = timezone.now()
    over = set(HubPack.objects.filter(end_time__lt=now).values_list('exam_id', flat=True))
    rows = [r for r in HubPin.objects.filter(student_id=student.pk)] if student else []
    found = None
    for row in rows or [HubPin(pin_hash=_dummy_hash())]:        # a full hash check even when nobody matches
        if check_password(pin, row.pin_hash) and row.exam_id not in over and student:
            found = row.exam_id
    if not found:
        return None
    from .chain import record
    record('signed_in', exam_id=found, student_id=student.pk)
    return student, str(found)
