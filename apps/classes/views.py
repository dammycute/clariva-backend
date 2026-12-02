import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.models import User
from apps.mixins import SchoolFilterMixin
from apps.same_school import TEACHING_ROLES
from rest_framework.exceptions import ValidationError

from .levels import SECTIONS
from .models import Class, Level
from .serializers import ClassSerializer, LevelSerializer, level_in_use


class LevelViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    """The levels a school teaches. Everyone in the school reads; admins change."""
    queryset = Level.objects.select_related('next_level').all()
    serializer_class = LevelSerializer

    def perform_create(self, serializer):
        last = (Level.objects.filter(school=self.request.user.school)
                .order_by('-order').values_list('order', flat=True).first() or 0)
        order = serializer.validated_data.get('order')
        serializer.validated_data['order'] = last + 10 if order is None else order
        return super().perform_create(serializer)

    def perform_destroy(self, instance):
        if level_in_use(instance.school_id, instance.name):
            raise ValidationError(
                {'error': f'{instance.name} has classes or fees. Switch it off instead.'})
        return super().perform_destroy(instance)

    @action(detail=False, methods=['post'])
    def set_section(self, request):
        """Switch every level of one section on or off, such as all of Primary."""
        section = request.data.get('section')
        if section not in SECTIONS:
            return Response({'error': 'Choose Early years, Primary, Junior secondary or Senior secondary.'},
                            status=status.HTTP_400_BAD_REQUEST)
        active = request.data.get('active')
        if not isinstance(active, bool):
            return Response({'error': 'Say whether the section is on or off.'},
                            status=status.HTTP_400_BAD_REQUEST)
        school = request.user.school
        with transaction.atomic():
            rows = Level.objects.filter(school=school, section=section)
            rows.update(is_active=active)
            self._log_activity(rows.first() or Level(school=school, name=section), 'updated')
        data = LevelSerializer(Level.objects.filter(school=school).select_related('next_level'),
                               many=True, context={'request': request}).data
        return Response(data)


class ClassViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = Class.objects.select_related('form_teacher').all()
    serializer_class = ClassSerializer

    @action(detail=False, methods=['post'])
    def create_level(self, request):
        """Create a whole level at once: JSS1 with arms A, B and C makes JSS1A, JSS1B, JSS1C.

        Nobody should have to add JSS1A, then JSS1B, then JSS1C one at a time.
        """
        school = getattr(request.user, 'school', None)
        if school is None:
            return Response({'error': 'No school is assigned to your account.'},
                            status=status.HTTP_400_BAD_REQUEST)

        year_group = ' '.join(str(request.data.get('year_group') or '').split())
        if not year_group:
            return Response({'error': 'Choose a level, such as JSS1.'},
                            status=status.HTTP_400_BAD_REQUEST)
        level = Level.objects.filter(school=school, name__iexact=year_group).first()
        if level is not None:
            if not level.is_active:
                return Response({'error': f'{level.name} is switched off. Switch it on in your levels first.'},
                                status=status.HTTP_400_BAD_REQUEST)
            year_group = level.name
        elif Level.objects.filter(school=school).exists():
            return Response({'error': 'That is not one of your levels. Choose a level from your list.'},
                            status=status.HTTP_400_BAD_REQUEST)
        else:
            year_group = year_group.upper()              # a school with no levels saved yet

        arms = self._arms_from(request.data.get('arms'))
        academic_year = str(request.data.get('academic_year') or '').strip() or None
        form_teacher = request.data.get('form_teacher') or None
        if form_teacher:
            try:
                known = User.objects.filter(pk=form_teacher, school=school, role__in=TEACHING_ROLES).exists()
            except (DjangoValidationError, ValueError):
                known = False
            if not known:
                return Response({'form_teacher': 'Choose a teacher from your school.'},
                                status=status.HTTP_400_BAD_REQUEST)

        created, skipped = [], []
        with transaction.atomic():
            for arm in arms:
                name = f'{year_group}{arm}'
                if Class.objects.filter(
                        school=school, name=name, academic_year=academic_year).exists():
                    skipped.append(name)
                    continue
                row = Class.objects.create(
                    school=school, name=name, year_group=year_group,
                    arm=arm or None, academic_year=academic_year,
                    form_teacher_id=form_teacher,
                )
                created.append({'id': str(row.pk), 'name': row.name, 'arm': row.arm})

        return Response(
            {'created': created, 'skipped': skipped, 'count': len(created)},
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @staticmethod
    def _arms_from(raw):
        """['A', 'B'] out of a list, 'A,B', a span 'A-C', or a count such as '3'."""
        if raw in (None, '', []):
            return ['']
        if isinstance(raw, (list, tuple)):
            arms = [str(a).strip().upper() for a in raw if str(a).strip()]
        else:
            text = str(raw).strip().upper()
            span = re.match(r'^([A-Z])\s*[-\u2013]\s*([A-Z])$', text)
            if span and span.group(1) <= span.group(2):
                arms = [chr(c) for c in range(ord(span.group(1)), ord(span.group(2)) + 1)]
            elif text.isdigit():
                arms = [chr(ord('A') + i) for i in range(int(text))]
            else:
                arms = [a for a in re.split(r'[\s,;]+', text) if a]
        cleaned = [re.sub(r'[^A-Z0-9]', '', a)[:2] for a in arms]
        return [a for a in cleaned if a][:12] or ['']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        teacher_id = self.request.query_params.get('teacher_id')

        if teacher_id == 'me' and user.role == 'teacher':
            qs = qs.filter(form_teacher=user)
        elif teacher_id:
            qs = qs.filter(form_teacher_id=teacher_id)
        return qs
