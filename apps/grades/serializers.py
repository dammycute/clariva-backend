from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.schools.models import DEFAULT_COMPONENTS
from .access import may_change_grade, may_enter_marks
from .models import MARKS, Grade, config_for_school

LEGACY_FIELD_MESSAGE = 'Send the marks as ca1, ca2, assignment and exam. The old scores object is ignored.'


class GradeSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()

    class Meta:
        model = Grade
        fields = [
            'id', 'school', 'student', 'subject', 'term', 'academic_year',
            'ca1', 'ca2', 'assignment', 'exam', 'total', 'grade',
            'results_status', 'submitted_by', 'submitted_at',
            'approved_by', 'approved_at', 'rejection_note', 'created_at',
            'student_name', 'subject_name',
        ]
        read_only_fields = ('school', 'total', 'grade', 'results_status', 'submitted_by',
                            'submitted_at', 'approved_by', 'approved_at')

    def get_student_name(self, obj):
        return obj.student.get_full_name() if obj.student else None

    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else None

    def to_internal_value(self, data):
        # The website used to send this object; the server dropped it silently and saved 0.
        if isinstance(data, dict) and 'scores' in data:
            raise serializers.ValidationError({'scores': LEGACY_FIELD_MESSAGE})
        return super().to_internal_value(data)

    def validate(self, attrs):
        user = getattr(self.context.get('request'), 'user', None)
        school_id = getattr(user, 'school_id', None)
        student = attrs.get('student', self.instance.student if self.instance else None)
        subject = attrs.get('subject', self.instance.subject if self.instance else None)
        school = getattr(student, 'school', None) or getattr(self.instance, 'school', None)

        if school is None or student is None or subject is None:
            raise serializers.ValidationError('A student and a subject are required.')
        if school_id and school.id != school_id:
            raise serializers.ValidationError('That student is not part of your school.')
        if student.role != 'student':
            raise serializers.ValidationError({'student': 'Choose a student account.'})
        if subject.school_id != school.id:
            raise serializers.ValidationError({'subject': 'That subject is not part of this school.'})

        if self.instance is None:
            # A new row: the values being sent are all there is to check.
            if not self._may_write(user, subject, student):
                raise PermissionDenied('You do not teach this subject or class.')
        else:
            # An existing row: who may touch it is decided by the row as it is now, and an
            # approved row may not move to another child, subject or term either.
            if not may_change_grade(user, self.instance):
                raise PermissionDenied('You do not teach this subject or class.')
            if self.instance.results_status == 'approved':
                locked = ('student', 'subject', 'term', 'academic_year') + MARKS
                changed = [
                    field for field in locked
                    if field in attrs and attrs[field] != getattr(self.instance, field)
                ]
                if changed:
                    raise serializers.ValidationError(
                        'These marks are approved. Ask a principal to send them back before editing them.'
                    )
            if not self._may_write(user, subject, student):
                raise PermissionDenied('You do not teach this subject or class.')

        self._check_marks(attrs, school, subject)
        return attrs

    @staticmethod
    def _may_write(user, subject, student):
        if user is None:
            return False
        if getattr(user, 'role', None) in ('super_admin', 'school_admin', 'admin_officer', 'principal'):
            return True
        return may_enter_marks(user, subject, student=student)

    @staticmethod
    def _check_marks(attrs, school, subject=None):
        config = config_for_school(school.id, getattr(subject, 'year_group', None), subject=subject)
        components = config.components if config else DEFAULT_COMPONENTS
        limits = {
            c.get('key'): c for c in components if c.get('key') in MARKS
        }
        for field in MARKS:
            if field not in attrs or attrs[field] is None:
                continue
            component = limits.get(field)
            label = (component or {}).get('label') or field.upper()
            if component is not None and component.get('enabled', True) is False:
                raise serializers.ValidationError({field: f'{label} is turned off in your grading settings.'})
            maximum = (component or {}).get('max')
            value = attrs[field]
            if value < 0:
                raise serializers.ValidationError({field: f'{label} cannot be less than 0.'})
            if maximum is not None and value > maximum:
                raise serializers.ValidationError({field: f'{label} cannot be more than {maximum}.'})
