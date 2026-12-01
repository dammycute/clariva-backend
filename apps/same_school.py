"""One rule for every school-scoped write: whatever a record points at belongs to its school.

``SchoolFilterMixin`` limits which records a user can reach. It does not look at the IDs sent
*inside* a write, such as the student on a bill or the teacher of a class. This does, once,
for every serializer a school ViewSet uses, including nested rows and many-to-many lists.
"""
from django.db import models
from rest_framework import serializers

# People are also checked for what they are, by the name of the field that holds them.
TEACHING_ROLES = ('teacher', 'principal')
ROLE_FOR_FIELD = {
    'student': (('student',), 'Choose a student.'),
    'teacher': (TEACHING_ROLES, 'Choose a teacher from your school.'),
    'form_teacher': (TEACHING_ROLES, 'Choose a teacher from your school.'),
}
NOT_YOURS = 'Choose a record from your own school.'


def _school_of(record):
    from apps.schools.models import School
    if isinstance(record, School):
        return True, record.pk
    if any(f.attname == 'school_id' for f in record._meta.concrete_fields):
        return True, record.school_id
    return False, None                       # shared reference data, such as a state


def _walk(value, field):
    """Every (field name, model instance) found anywhere inside validated data."""
    if isinstance(value, models.Model):
        yield field, value
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from _walk(inner, key)
    elif isinstance(value, (list, tuple, set, models.QuerySet)):
        for inner in value:
            yield from _walk(inner, field)


def check_same_school(data, school_id=None):
    """Raise a ValidationError unless every related record belongs to ``school_id``.

    ``school_id`` is None only for a platform admin creating something new. Then the related
    records must at least all belong to one and the same school.
    """
    for field, record in _walk(data, ''):
        if field == 'school':
            continue                         # set by the server, never trusted from the client
        scoped, owner = _school_of(record)
        if not scoped:
            continue
        if school_id is None:
            school_id = owner
        if owner is None or owner != school_id:
            raise serializers.ValidationError({field or 'detail': NOT_YOURS})
        rule = ROLE_FOR_FIELD.get(field)
        role = getattr(record, 'role', None)
        if rule and role is not None and role not in rule[0]:
            raise serializers.ValidationError({field: rule[1]})
    return school_id
