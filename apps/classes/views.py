import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.models import User
from apps.mixins import SchoolFilterMixin
from apps.exams.models import StudentSubject, Subject
from apps.same_school import TEACHING_ROLES
from rest_framework.exceptions import PermissionDenied, ValidationError

from .levels import SECTIONS, class_name
from apps.permissions import ADMIN_ROLES, STAFF_WRITE_ROLES
from .models import Class, Level, SubjectGroup, TeachingAssignment
from .serializers import (
    ClassSerializer, LevelSerializer, SubjectGroupSerializer, TeachingAssignmentSerializer, level_in_use,
)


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

    def perform_update(self, serializer):
        was_on = serializer.instance.is_active
        level = super().perform_update(serializer)
        if level.is_active and not was_on:
            from apps.schools.signals import create_default_subjects
            create_default_subjects(level.school, year_groups=[level.name])
        return level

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
            if active:
                from apps.schools.signals import create_default_subjects
                create_default_subjects(school, year_groups=list(rows.values_list('name', flat=True)))
            self._log_activity(rows.first() or Level(school=school, name=section), 'updated')
        data = LevelSerializer(Level.objects.filter(school=school).select_related('next_level'),
                               many=True, context={'request': request}).data
        return Response(data)



class TeachingAssignmentViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    """Which teacher has which class for a subject. Admins write; a teacher reads their own."""
    queryset = TeachingAssignment.objects.select_related('teacher', 'subject', 'class_group').all()
    serializer_class = TeachingAssignmentSerializer
    read_roles = STAFF_WRITE_ROLES

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.user.role == 'teacher':
            qs = qs.filter(teacher=self.request.user)
        return qs

    @action(detail=False, methods=['post'])
    def assign(self, request):
        """Set who teaches a subject in some classes, in one go.

        `classes` is a list of class ids, or 'all' for every class of the subject's year group.
        With a teacher, those classes get that teacher (replacing anyone given before). With
        'all' it also sets the subject's default teacher and clears the exceptions: "the same
        teacher for all JSS1". Without a teacher, the listed classes go back to the default.
        """
        school = request.user.school
        subject = (Subject.objects.filter(pk=request.data.get('subject'), school=school).first()
                   if _is_id(request.data.get('subject')) else None)
        if subject is None:
            return Response({'error': 'Choose a subject from your school.'}, status=status.HTTP_400_BAD_REQUEST)

        teacher_id = request.data.get('teacher') or None
        teacher = None
        if teacher_id:
            teacher = (User.objects.filter(pk=teacher_id, school=school, role__in=TEACHING_ROLES).first()
                       if _is_id(teacher_id) else None)
            if teacher is None:
                return Response({'error': 'Choose a teacher from your school.'}, status=status.HTTP_400_BAD_REQUEST)

        year_classes = Class.objects.filter(school=school, year_group__iexact=subject.year_group or '')
        raw = request.data.get('classes')
        every_class = raw == 'all'
        if every_class:
            chosen = list(year_classes)
        else:
            ids = raw if isinstance(raw, list) else []
            if not ids or not all(_is_id(i) for i in ids):
                return Response({'error': 'Choose at least one class.'}, status=status.HTTP_400_BAD_REQUEST)
            chosen = list(year_classes.filter(pk__in=ids))
            if len(chosen) != len(set(map(str, ids))):
                return Response(
                    {'error': f'Every class must be a {subject.year_group} class of your school, '
                              f'because {subject.name} is a {subject.year_group} subject (year group mismatch).'},
                    status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if every_class and teacher is not None:
                subject.teacher = teacher
                subject.save(update_fields=['teacher'])
                TeachingAssignment.objects.filter(subject=subject).delete()
            else:
                TeachingAssignment.objects.filter(subject=subject, class_group__in=chosen).delete()
                if teacher is not None:
                    TeachingAssignment.objects.bulk_create([
                        TeachingAssignment(school=school, teacher=teacher, subject=subject, class_group=c)
                        for c in chosen])
        return Response({'subject': str(subject.pk), 'classes': [str(c.pk) for c in chosen],
                         'teacher': str(teacher.pk) if teacher else None})

    @action(detail=False, methods=['get'])
    def grid(self, request):
        """Subjects by classes of one year group, each cell showing who teaches it today.

        Without `year_group` it lists every class and subject of the school's levels.
        `unmatched_subjects` are all subjects whose year group is not one of the school's levels.
        """
        if request.user.role not in ADMIN_ROLES:
            raise PermissionDenied('Only school staff who manage the school can open this.')
        school = request.user.school
        if school is None:
            return Response({'classes': [], 'subjects': [], 'unmatched_subjects': []})
        year_group = (request.query_params.get('year_group') or '').strip()

        classes = Class.objects.filter(school=school).select_related('form_teacher')
        subjects = Subject.objects.filter(school=school).select_related('teacher')
        if year_group:
            classes = classes.filter(year_group__iexact=year_group)
            subjects = subjects.filter(year_group__iexact=year_group)
        classes = list(classes.order_by('year_group', 'name'))
        subjects = list(subjects.order_by('year_group', 'name'))

        overrides = {}
        for row in TeachingAssignment.objects.filter(school=school).select_related('teacher'):
            overrides.setdefault((row.subject_id, row.class_group_id), []).append(row.teacher)

        def cell(subject, cls):
            if (subject.year_group or '').lower() != (cls.year_group or '').lower():
                return None
            given = overrides.get((subject.pk, cls.pk))
            teacher = given[0] if given else subject.teacher
            return {
                'class_id': str(cls.pk),
                'teacher_id': str(teacher.pk) if teacher else None,
                'teacher_name': teacher.get_full_name() if teacher else None,
                'is_override': bool(given),
                'teacher_ids': [str(t.pk) for t in given] if given else None,
            }

        known = {n.lower() for n in Level.objects.filter(school=school).values_list('name', flat=True)}
        unmatched = [s for s in Subject.objects.filter(school=school).order_by('year_group', 'name')
                     if (s.year_group or '').lower() not in known]
        matched = [s for s in subjects if (s.year_group or '').lower() in known or year_group]
        return Response({
            'classes': [{'id': str(c.pk), 'name': c.name, 'year_group': c.year_group,
                         'form_teacher': str(c.form_teacher_id) if c.form_teacher_id else None,
                         'form_teacher_name': c.form_teacher.get_full_name() if c.form_teacher_id else None}
                        for c in classes],
            'subjects': [{'id': str(s.pk), 'name': s.name, 'year_group': s.year_group,
                          'default_teacher': str(s.teacher_id) if s.teacher_id else None,
                          'cells': [c for c in (cell(s, k) for k in classes) if c]}
                         for s in matched],
            'unmatched_subjects': [{'id': str(s.pk), 'name': s.name, 'year_group': s.year_group}
                                   for s in unmatched],
        })


def _is_id(value):
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


class SubjectGroupViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    """Named sets of subjects for a year group, such as Science in SS1. Admins write."""
    queryset = SubjectGroup.objects.prefetch_related('subjects').all()
    serializer_class = SubjectGroupSerializer
    read_roles = STAFF_WRITE_ROLES

    @action(detail=True, methods=['post'])
    def apply(self, request, pk=None):
        """Tick the group's subjects for students: a list of `students`, or a whole `class_id`."""
        group = self.get_object()
        school = request.user.school
        year = str(request.data.get('academic_year') or '').strip()
        if not year:
            return Response({'error': 'Choose the academic year.'}, status=status.HTTP_400_BAD_REQUEST)
        if request.data.get('class_id'):
            if not _is_id(request.data.get('class_id')):
                return Response({'error': 'Choose a class from your school.'}, status=status.HTTP_400_BAD_REQUEST)
            students = list(User.objects.filter(
                school=school, role='student', student_profile__class_group_id=request.data['class_id'],
                student_profile__student_status='active'))
        else:
            ids = request.data.get('students')
            if not isinstance(ids, list) or not ids or not all(_is_id(i) for i in ids):
                return Response({'error': 'Choose at least one student.'}, status=status.HTTP_400_BAD_REQUEST)
            students = list(User.objects.filter(school=school, role='student', pk__in=ids))
            if len(students) != len(set(map(str, ids))):
                return Response({'error': 'Choose students from your own school.'},
                                status=status.HTTP_400_BAD_REQUEST)
        added = 0
        with transaction.atomic():
            for student in students:
                for subject in group.subjects.all():
                    _, created = StudentSubject.objects.get_or_create(
                        school=school, student=student, subject=subject, academic_year=year)
                    added += created
        return Response({'students': len(students), 'subjects_added': added})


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
                name = class_name(year_group, arm)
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
        """Arms out of a list, "A, B", "Gold, Blue", a span "A-C", or a count such as "3".

        Each arm is kept as written (up to 10 characters), so "Gold" stays "Gold"."""
        if raw in (None, '', []):
            return ['']
        if isinstance(raw, (list, tuple)):
            arms = [str(a).strip() for a in raw if str(a).strip()]
        else:
            text = str(raw).strip()
            span = re.match(r'^([A-Za-z])\s*[-\u2013]\s*([A-Za-z])$', text)
            if span and span.group(1).upper() <= span.group(2).upper():
                arms = [chr(c) for c in range(ord(span.group(1).upper()), ord(span.group(2).upper()) + 1)]
            elif text.isdigit():
                arms = [chr(ord('A') + i) for i in range(min(int(text), 12))]
            elif re.search(r'[,;\n]', text):
                arms = [a for a in re.split(r'[,;\n]+', text) if a.strip()]
            else:
                arms = [a for a in text.split() if a]
        out = []
        for arm in arms:
            arm = re.sub(r'[^A-Za-z0-9 ]', '', arm).strip()[:10]
            arm = arm.upper() if len(arm) <= 2 else arm.title()
            if arm and arm not in out:
                out.append(arm)
        return out[:12] or ['']

    @action(detail=False, methods=['post'])
    def build(self, request):
        """Make the classes for several levels at once. `levels` is a list of ``{level, arms}`` where
        arms is "A-C", "3", "Gold, Blue" or a list. With `preview` nothing is made: it only says what
        would be, so the person sees "This will create 18 classes" first. Classes that already exist
        are kept, so running it again changes nothing."""
        school = getattr(request.user, 'school', None)
        if school is None:
            return Response({'error': 'No school is assigned to your account.'}, status=status.HTTP_400_BAD_REQUEST)
        entries = request.data.get('levels')
        if not isinstance(entries, list) or not entries or len(entries) > 40:
            return Response({'error': 'Choose the levels and their arms.'}, status=status.HTTP_400_BAD_REQUEST)
        preview = request.data.get('preview') in (True, 'true', '1', 1)
        year = str(request.data.get('academic_year') or '').strip() or school.current_academic_year
        levels = {l.name.lower(): l for l in Level.objects.filter(school=school)}
        existing = {c.name.lower() for c in Class.objects.filter(school=school)}
        will_create, already, seen, asked = [], [], set(), 0
        for entry in entries:
            if not isinstance(entry, dict):
                return Response({'error': 'Choose the levels and their arms.'}, status=status.HTTP_400_BAD_REQUEST)
            name = ' '.join(str(entry.get('level') or '').split())
            level = levels.get(name.lower())
            if level is None:
                return Response({'error': f'"{name}" is not one of your levels.'}, status=status.HTTP_400_BAD_REQUEST)
            if not level.is_active:
                return Response({'error': f'{level.name} is switched off. Switch it on in Settings first.'},
                                status=status.HTTP_400_BAD_REQUEST)
            if level.pk in seen:
                return Response({'error': f'{level.name} is listed twice.'}, status=status.HTTP_400_BAD_REQUEST)
            seen.add(level.pk)
            single = entry.get('single') in (True, 'true', '1', 1)         # one class with no arm, like Creche
            if entry.get('arms') in (None, '', []) and not single:
                continue
            asked += 1
            for arm in self._arms_from('' if single else entry.get('arms')):
                class_label = class_name(level.name, arm)
                if class_label.lower() in existing:
                    already.append(class_label)
                elif class_label.lower() not in {c['name'].lower() for c in will_create}:
                    will_create.append({'name': class_label, 'level': level.name, 'arm': arm})
        if asked == 0:
            return Response({'error': 'Choose the arms for at least one level.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(will_create) > 60:
            return Response({'error': f'That would make {len(will_create)} classes at once. Do the most at a time: 60.'},
                            status=status.HTTP_400_BAD_REQUEST)
        created = False
        if will_create and not preview:
            with transaction.atomic():
                Class.objects.bulk_create([
                    Class(school=school, name=c['name'], year_group=c['level'], arm=c['arm'] or None,
                          academic_year=year) for c in will_create])
            created = True
        return Response({'will_create': will_create, 'already_exist': already, 'count': len(will_create),
                         'created': created, 'academic_year': year},
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        teacher_id = self.request.query_params.get('teacher_id')

        if teacher_id == 'me' and user.role == 'teacher':
            from apps.teaching import classes_taught_by
            qs = qs.filter(pk__in=classes_taught_by(user).values('pk'))
        elif teacher_id:
            qs = qs.filter(form_teacher_id=teacher_id)
        return qs
