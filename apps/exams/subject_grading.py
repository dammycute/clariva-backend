"""A subject's own split of the marks: GET to read, PUT to set, DELETE to go back to the school's.

Who may set it: school admins and the teacher of that subject. Nobody else, and never another school's subject.
Teachers in one school can use different splits (CA 30 and exam 70 for one, 40 and 60 for another); the grade
letters and the total stay the school's, so results remain comparable.
"""
from django.db import transaction
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.permissions import ADMIN_ROLES
from apps.schools.grading import check_subject_marks, grading_for
from apps.teaching import teaches

from .models import Subject, SubjectGrading


def _may_set(user, subject):
    if user.role in ADMIN_ROLES:
        return True
    return user.role == 'teacher' and teaches(user, subject)


def _marks_too_big(subject, components):
    """A plain sentence when saved marks would no longer fit the new split, else None."""
    from apps.grades.models import Grade
    limits = {c['key']: (c['max'] if c.get('enabled', True) is not False else 0) for c in components}
    for key in ('ca1', 'ca2', 'assignment', 'exam'):
        limit = limits.get(key, 0)
        label = next((c.get('label') for c in components if c['key'] == key), key.upper())
        if Grade.objects.filter(subject=subject, **{f'{key}__gt': limit}).exists():
            return (f'Some saved {label} marks are above {limit:g}. Correct those marks first, '
                    'then change the split.')
    return None


def _payload(subject):
    scale = grading_for(subject.school_id, subject.year_group, subject=subject)
    school = grading_for(subject.school_id, subject.year_group)
    return {
        'subject': str(subject.id),
        'is_custom': SubjectGrading.objects.filter(subject=subject).exists(),
        'components': scale.components,
        'school_components': school.components,
        'grade_boundaries': scale.grade_boundaries,
        'total_possible': scale.total_possible,
    }


class SubjectGradingView(APIView):
    permission_classes = (IsAuthenticated,)

    def _subject(self, request, pk):
        user = request.user
        if user.role != 'super_admin' and not user.school_id:
            return None
        qs = Subject.objects.all() if user.role == 'super_admin' else Subject.objects.filter(school_id=user.school_id)
        return qs.filter(pk=pk).first()

    def get(self, request, pk):
        subject = self._subject(request, pk)
        if subject is None:
            return Response({'error': 'Subject not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_payload(subject))

    def put(self, request, pk):
        subject = self._subject(request, pk)
        if subject is None:
            return Response({'error': 'Subject not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_set(request.user, subject):
            return Response({'error': 'You do not teach this subject.'}, status=status.HTTP_403_FORBIDDEN)
        components = request.data.get('components')
        base = grading_for(subject.school_id, subject.year_group)
        problems = check_subject_marks(components, base)
        if not problems:
            clean = [{'key': c['key'], 'label': str(c['label']).strip(), 'max': c['max'],
                      'enabled': c.get('enabled', True) is not False} for c in components]
            problem = _marks_too_big(subject, clean)
            problems = [problem] if problem else []
        if problems:
            return Response({'error': problems[0], 'errors': problems}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            SubjectGrading.objects.update_or_create(
                subject=subject,
                defaults={'school_id': subject.school_id, 'components': clean, 'updated_by': request.user})
        return Response(_payload(subject))

    def delete(self, request, pk):
        subject = self._subject(request, pk)
        if subject is None:
            return Response({'error': 'Subject not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not _may_set(request.user, subject):
            return Response({'error': 'You do not teach this subject.'}, status=status.HTTP_403_FORBIDDEN)
        base = grading_for(subject.school_id, subject.year_group)
        problem = _marks_too_big(subject, base.components)
        if problem:
            return Response({'error': problem}, status=status.HTTP_400_BAD_REQUEST)
        SubjectGrading.objects.filter(subject=subject).delete()
        return Response(_payload(subject))
