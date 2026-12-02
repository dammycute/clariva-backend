from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone

from apps.messaging import events
from apps.mixins import SchoolFilterMixin
from apps.permissions import ADMIN_ROLES
from apps.accounts.models import User
from apps.exams.models import ReportCard
from apps.staff.permissions import IsSchoolAdminRole
from .serializers import ReportCardSerializer


def _card_line(grade):
    """One subject on a report card. A blank mark stays blank; zero is a real mark."""
    number = lambda value: None if value is None else float(value)
    return {
        'subject': grade.subject.name if grade.subject else 'Unknown',
        'scores': {key: number(getattr(grade, key)) for key in ('ca1', 'ca2', 'assignment', 'exam')},
        'total': number(grade.total),
        'grade': grade.grade,
    }


class ReportCardViewSet(SchoolFilterMixin, viewsets.ReadOnlyModelViewSet):
    queryset = ReportCard.objects.select_related('student', 'student__student_profile__class_group').all()
    serializer_class = ReportCardSerializer
    read_roles = ADMIN_ROLES + ('student',)

    def get_permissions(self):
        admin_only = {'release', 'unrelease', 'release_class', 'generate'}
        if self.action in admin_only:
            return [IsSchoolAdminRole()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if user.role == 'student':
            qs = qs.filter(student=user, is_released=True)

        student_id = self.request.query_params.get('student_id')
        class_id = self.request.query_params.get('class_id')
        term = self.request.query_params.get('term')
        academic_year = self.request.query_params.get('academic_year')
        if student_id:
            qs = qs.filter(student_id=student_id)
        if class_id:
            qs = qs.filter(student__student_profile__class_group_id=class_id)
        if term:
            qs = qs.filter(term=term)
        if academic_year:
            qs = qs.filter(academic_year=academic_year)
        return qs

    @action(detail=True, methods=['post'])
    def release(self, request, pk=None):
        card = self.get_object()
        card.is_released = True
        card.released_at = timezone.now()
        card.released_by = request.user
        card.save()
        events.safely(events.report_cards_released, card.school, card.term, card.academic_year, [card.student])   # E1
        return Response({'status': 'released'})

    @action(detail=True, methods=['post'])
    def unrelease(self, request, pk=None):
        card = self.get_object()
        card.is_released = False
        card.released_at = None
        card.released_by = None
        card.save()
        return Response({'status': 'unreleased'})

    @action(detail=False, methods=['post'])
    def release_class(self, request):
        """Release every unreleased card of one class for one term: all of them or none."""
        class_id = request.data.get('class_id')
        term = request.data.get('term')
        academic_year = request.data.get('academic_year')
        if not all([class_id, term, academic_year]):
            return Response({'error': 'class_id, term, and academic_year required'}, status=400)
        try:
            cards = self.get_queryset().filter(
                student__student_profile__class_group_id=class_id, term=term,
                academic_year=academic_year, is_released=False)
            with transaction.atomic():
                released, told = 0, []
                for card in cards.select_for_update(of=('self',)):
                    card.is_released, card.released_at, card.released_by = True, timezone.now(), request.user
                    card.save()                      # one by one, so each release is audited
                    released += 1
                    told.append(card)
        except (DjangoValidationError, ValueError):
            return Response({'error': 'Choose a class from your school.'}, status=400)
        if told:                                                                                   # E1, after the release is saved
            events.safely(events.report_cards_released, told[0].school, term, academic_year, [c.student for c in told])
        return Response({'released': released})

    @action(detail=False, methods=['post'])
    def generate(self, request):
        """Build a class's report cards from **approved** marks.

        A released card never changes here: families have seen it. Unrelease it first. Places
        are worked out over every card of the class, but written only to unreleased ones.
        """
        from apps.classes.models import Class
        from apps.exams.models import Subject
        from apps.grades.models import HAS_MARKS, Grade
        from apps.schools.grading import grading_for

        class_id = request.data.get('class_id')
        term = request.data.get('term')
        academic_year = request.data.get('academic_year')
        if not all([class_id, term, academic_year]):
            return Response({'error': 'class_id, term, and academic_year required'}, status=400)

        school = request.user.school
        try:
            cls = Class.objects.filter(pk=class_id, school=school).first()
        except (DjangoValidationError, ValueError):
            cls = None
        if cls is None:
            return Response({'error': 'Choose a class from your school.'}, status=400)
        students = list(User.objects.filter(
            role='student', student_profile__class_group=cls,
            student_profile__student_status='active', school=school))
        if not students:
            return Response({'error': 'No active students in this class'}, status=400)
        if not cls.year_group:
            return Response(
                {'error': 'This class has no year group assigned. Set the year group on the class before generating report cards.'},
                status=400)
        subject_ids = list(Subject.objects.filter(school=school, year_group=cls.year_group)
                           .values_list('id', flat=True))
        if not subject_ids:
            return Response(
                {'error': f'No subjects found for year group {cls.year_group}. Add subjects before generating report cards.'},
                status=400)

        scale = grading_for(school.id, cls.year_group)
        max_per_subject = scale.total_possible
        grading_key = sorted(scale.grade_boundaries or [], key=lambda b: b['min_pct'], reverse=True)
        period = {'school': school, 'term': term, 'academic_year': academic_year}

        marks = {}
        for g in (Grade.objects.filter(HAS_MARKS, student__in=students, results_status='approved',
                                       subject_id__in=subject_ids, **period)
                  .select_related('subject').order_by('subject__name')):
            marks.setdefault(g.student_id, []).append(g)

        generated, skipped = [], []
        with transaction.atomic():
            released = set(ReportCard.objects.select_for_update()
                           .filter(student__in=students, is_released=True, **period)
                           .values_list('student_id', flat=True))
            for student in students:
                reason = None
                if student.pk in released:
                    reason = 'Already released. Unrelease it first to change it.'
                elif student.pk not in marks:
                    reason = 'No approved marks yet.'
                if reason:
                    skipped.append({'student': student.get_full_name(), 'reason': reason})
                    continue
                rows = marks[student.pk]
                totals = [g.total for g in rows if g.total is not None]
                total = sum(totals, Decimal('0'))
                card, _ = ReportCard.objects.update_or_create(
                    student=student, term=term, academic_year=academic_year,
                    defaults={
                        'school': school,
                        'grades': [_card_line(g) for g in rows],
                        'total_score': total,
                        'total_possible': Decimal(str(len(totals) * max_per_subject)),
                        'grading_key': grading_key,
                        'average': (total / len(totals)).quantize(Decimal('0.01')) if totals else None,
                    },
                )
                generated.append(card.pk)

            # Equal averages share a place: 1, 1, 3.
            ranked = list(ReportCard.objects.filter(student__student_profile__class_group=cls,
                                                    average__isnull=False, **period).order_by('-average'))
            place, previous = 0, None
            for position, card in enumerate(ranked, 1):
                if card.average != previous:
                    place, previous = position, card.average
                if not card.is_released and card.class_rank != place:
                    card.class_rank = place
                    card.save(update_fields=['class_rank'])

        return Response({'generated': len(generated),
                         'skipped': [s['student'] for s in skipped],
                         'skipped_details': skipped})
