from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import transaction
from django.db.models import Q
from apps.mixins import SchoolFilterMixin
from apps.billing.services import check_capacity
from apps.accounts.models import User, StudentAccessCode
from apps.staff.permissions import IsSchoolAdminRole
from rest_framework.exceptions import PermissionDenied
from apps.permissions import ADMIN_ROLES, STAFF_WRITE_ROLES, IsStaffRole
from apps.accounts.sessions import end_session
from apps.history import archive_student, person_has_history
from apps.fees.services import FeeService
from . import promotion
from .serializers import StudentSerializer, has_login, new_password, parent_login, platform_domain


def _is_uuid(value):
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


class StudentViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = User.objects.filter(role='student').select_related('student_profile__class_group').all()
    serializer_class = StudentSerializer

    def get_permissions(self):
        admin_only = {'promote', 'promote_preview', 'promotions', 'undo_promotion'}
        if self.action in admin_only:
            return [IsSchoolAdminRole()]
        # A form teacher adds students, imports them and hands out the logins for
        # their own class, so these are open to staff. The checks below still keep
        # them inside their own class.
        if self.action in ('bulk_create_accounts', 'reset_password', 'reset_parent_password',
                           'create_account', 'sign_out_everywhere', 'regenerate_logins',
                           'create', 'import_csv'):
            return [IsStaffRole()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset().filter(role='student')
        user = self.request.user

        # Student self-access
        if user.role == 'student':
            return qs.filter(id=user.id)
        if user.role == 'parent':
            return qs.none()

        # Teacher scoping
        if user.role == 'teacher':
            # Their form classes only. A teacher with none sees nothing, not everybody.
            teacher_classes = user.class_set.values_list('id', flat=True)
            if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
                # Reading: also the classes they teach a subject in. Changing a student stays with the form teacher.
                from apps.teaching import classes_taught_by
                teacher_classes = classes_taught_by(user).values_list('id', flat=True)
            qs = qs.filter(student_profile__class_group_id__in=teacher_classes)

        student_status = self.request.query_params.get('status')
        class_id = self.request.query_params.get('class_id')
        search = self.request.query_params.get('search')
        if student_status:
            qs = qs.filter(student_profile__student_status=student_status)
        if class_id:
            qs = qs.filter(student_profile__class_group_id=class_id)
        if search:
            qs = qs.filter(first_name__icontains=search) | qs.filter(
                last_name__icontains=search)
        return qs

    @action(detail=False, methods=['post'])
    def import_csv(self, request):
        """Create students from CSV text. Admission numbers and usernames are always generated.

        Columns: full_name (or first_name + last_name), gender, guardian_name, guardian_phone,
        guardian_email, and optionally class (a class name from this school). An admission_no
        column, if present, is ignored.
        """
        import csv, io
        from apps.classes.models import Class
        from apps.students.models import StudentProfile
        from .serializers import next_admission_no, student_credentials, unique_username

        csv_data = (request.data.get('csv', '') or '').lstrip('﻿')
        default_class_id = request.data.get('class_id') or None
        school = request.user.school
        classes = {c.name.strip().lower(): c for c in Class.objects.filter(school=school)}
        if default_class_id and not Class.objects.filter(pk=default_class_id, school=school).exists():
            return Response({'error': 'Choose a class from your school.'}, status=status.HTTP_400_BAD_REQUEST)
        # A form teacher imports into their own class only, never another teacher's.
        my_class_ids = None
        if request.user.role == 'teacher':
            my_class_ids = {str(c) for c in Class.objects.filter(
                school=school, form_teacher=request.user).values_list('id', flat=True)}
            if not my_class_ids:
                return Response({
                    'error': 'No class is assigned to you yet. Ask the school admin to set you as the form teacher.',
                }, status=status.HTTP_403_FORBIDDEN)
            if default_class_id and str(default_class_id) not in my_class_ids:
                return Response({'error': 'That class is not one of yours.'},
                                status=status.HTTP_403_FORBIDDEN)

        reader = csv.DictReader(io.StringIO(csv_data))
        reader.fieldnames = [(f or '').strip().lower() for f in (reader.fieldnames or [])]
        headers = [f for f in (reader.fieldnames or []) if f]
        if headers and not ({'full_name', 'first_name', 'last_name'} & set(headers)):
            return Response({
                'error': 'The first row must name the columns. No name column was found. '
                         f'Saw: {", ".join(headers)}. Use full_name, or first_name and last_name.',
            }, status=status.HTTP_400_BAD_REQUEST)
        parsed, errors = [], []
        for i, raw in enumerate(reader, start=2):
            row = {k: (v or '').strip() for k, v in raw.items() if k}
            name = row.get('full_name') or f"{row.get('first_name', '')} {row.get('last_name', '')}".strip()
            if not name:
                errors.append(f'Row {i}: missing name (use full_name, or first_name and last_name)')
                continue
            first, _, last = name.partition(' ')
            class_name = row.get('class', '')
            cls = classes.get(class_name.lower()) if class_name else None
            if class_name and not cls:
                errors.append(f'Row {i}: class "{class_name}" was not found')
                continue
            if cls and my_class_ids is not None and str(cls.id) not in my_class_ids:
                errors.append(f'Row {i}: class "{class_name}" is not one of your classes')
                continue
            parsed.append({'row': i, 'name': name, 'first': first, 'last': last.strip(), 'cls': cls, 'data': row})

        if my_class_ids is not None and parsed and not default_class_id \
                and all(item['cls'] is None for item in parsed):
            return Response({
                'error': 'Choose one of your classes for these students, or add a class column.',
            }, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # No half imports: if the file does not fit the plan, import nothing at all.
            check_capacity(school, len(parsed))
            created, students = self._create_imported(school, parsed, default_class_id, errors)
        return Response({'created': created, 'errors': errors, 'students': students})

    def _create_imported(self, school, parsed, default_class_id, errors):
        """Create the rows that passed the checks. One bad row is reported, not fatal."""
        from apps.students.models import StudentProfile
        from .serializers import next_admission_no, student_credentials

        created, students = 0, []
        for item in parsed:
            row, name, cls = item['data'], item['name'], item['cls']
            try:
                with transaction.atomic():
                    adm = next_admission_no(school)
                    username, email, password = student_credentials(school, adm)
                    user = User(school=school, username=username, email=email,
                                first_name=item['first'], last_name=item['last'],
                                gender=row.get('gender') or None, role='student')
                    # The import makes a working login, not just a record.
                    user.set_password(password)
                    user.save()
                    StudentProfile.objects.create(
                        user=user, school=school, admission_no=adm,
                        class_group_id=cls.id if cls else default_class_id,
                        guardian_name=row.get('guardian_name') or None,
                        guardian_phone=row.get('guardian_phone') or None,
                        guardian_email=row.get('guardian_email') or None,
                        student_status='active',
                    )
                    parent_password = parent_login(user)
                FeeService.invoice_student(user)
                created += 1
                students.append({'name': name, 'admission_no': adm, 'email': email,
                                 'password': password, 'parent_password': parent_password})
            except Exception as e:
                errors.append(f'Row {item["row"]}: {e}')
        return created, students

    @action(detail=False, methods=['post'])
    def promote_preview(self, request):
        return Response(promotion.preview(
            request.user.school, request.data.get('student_ids'), request.data.get('target_class_id')))

    @action(detail=False, methods=['post'])
    def promote(self, request):
        return Response(promotion.promote(
            request.user, request.data.get('student_ids'), request.data.get('target_class_id')))

    @action(detail=False, methods=['get'])
    def promotions(self, request):
        return Response(promotion.recent(request.user.school))

    @action(detail=False, methods=['post'])
    def undo_promotion(self, request):
        return Response(promotion.undo(request.user, request.data.get('batch')))

    def _sanitize_admission(self, admission_no):
        return admission_no.replace('/', '-').replace(' ', '-').replace('.', '-').lower()

    def _generate_student_username(self, admission_no, school):
        base = f'student.{self._sanitize_admission(admission_no)}'
        username = base
        counter = 1
        while User.objects.filter(username=username).exists():
            username = f'{base}{counter}'
            counter += 1
        return username

    def _give_login(self, student):
        """A new login for a student who has none. Returns the details to hand out."""
        from .logins import give_login
        return give_login(student)

    @action(detail=True, methods=['post'])
    def create_account(self, request, pk=None):
        student = self.get_object()
        if has_login(student):
            return Response({'error': 'Account already exists'}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            details = self._give_login(student)
            details['parent_password'] = parent_login(student)
        return Response(details, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'])
    def bulk_create_accounts(self, request):
        """Make whatever is missing in a class: student logins, parent logins, or both.
        An empty password in a row means that login already existed and was left alone."""
        class_id = request.data.get('class_id')
        if not class_id:
            return Response({'error': 'class_id required'}, status=status.HTTP_400_BAD_REQUEST)
        if request.user.role == 'teacher':
            from apps.classes.models import Class
            if not Class.objects.filter(
                    pk=class_id, form_teacher=request.user, school=request.user.school).exists():
                return Response({'error': 'That class is not one of yours.'},
                                status=status.HTTP_403_FORBIDDEN)
        students = User.objects.filter(
            student_profile__class_group_id=class_id, school=request.user.school, role='student',
        ).select_related('student_profile', 'school')
        created = []
        for student in students:
            with transaction.atomic():
                if has_login(student):
                    sp = student.student_profile
                    details = {'admission_no': sp.admission_no, 'email': student.email, 'password': ''}
                else:
                    details = self._give_login(student)
                details['parent_password'] = parent_login(student)
            if details['password'] or details['parent_password']:
                created.append({'name': student.get_full_name(), **details})
        return Response({'created': created})

    @action(detail=False, methods=['post'])
    def regenerate_logins(self, request):
        """New passwords for students who already have logins: a whole class (`class_id`) or a
        list (`students`). `include_parents` also makes a new parent password for each child.

        Old passwords and sign-ins stop working. The passwords are shown once, so the answer also
        carries the school code to print on the slips.
        """
        from apps.classes.models import Class
        school = request.user.school
        if school is None:
            return Response({'error': 'No school is assigned to your account.'}, status=status.HTTP_400_BAD_REQUEST)
        mine = None
        if request.user.role == 'teacher':
            mine = set(Class.objects.filter(school=school, form_teacher=request.user).values_list('id', flat=True))

        class_id, ids = request.data.get('class_id'), request.data.get('students')
        if class_id:
            cls = Class.objects.filter(pk=class_id, school=school).first() if _is_uuid(class_id) else None
            if cls is None:
                return Response({'error': 'Choose a class from your school.'}, status=status.HTTP_404_NOT_FOUND)
            if mine is not None and cls.id not in mine:
                return Response({'error': 'That class is not one of yours.'}, status=status.HTTP_403_FORBIDDEN)
            students = list(User.objects.filter(school=school, role='student',
                                                student_profile__class_group=cls).select_related('student_profile'))
        elif isinstance(ids, list) and ids and all(_is_uuid(i) for i in ids):
            students = list(User.objects.filter(school=school, role='student', pk__in=ids)
                            .select_related('student_profile'))
            if len(students) != len(set(map(str, ids))):
                return Response({'error': 'Choose students from your own school.'}, status=status.HTTP_400_BAD_REQUEST)
            if mine is not None and any(
                    getattr(getattr(st, 'student_profile', None), 'class_group_id', None) not in mine for st in students):
                return Response({'error': 'You can only do this for students in your own class.'},
                                status=status.HTTP_403_FORBIDDEN)
        else:
            return Response({'error': 'Choose a class or some students.'}, status=status.HTTP_400_BAD_REQUEST)

        from .logins import regenerate
        logins = regenerate(students, include_parents=bool(request.data.get('include_parents')))
        return Response({'school_code': school.subdomain, 'logins': logins})

    @action(detail=False, methods=['post'])
    def link_siblings(self, request):
        """One shared parent login for brothers and sisters. An admin says who they are: students
        are never joined by name, and nothing here guesses. Needs at least two students."""
        from apps.guardian.services import link_siblings
        if request.user.role not in ADMIN_ROLES:
            raise PermissionDenied('Only school admins can join brothers and sisters.')
        ids = request.data.get('students')
        if not (isinstance(ids, list) and len(ids) >= 2 and all(_is_uuid(i) for i in ids)):
            return Response({'error': 'Choose at least two students.'}, status=status.HTTP_400_BAD_REQUEST)
        students = list(User.objects.filter(school=request.user.school, role='student', pk__in=ids))
        if len(students) != len(set(map(str, ids))):
            return Response({'error': 'Choose students from your own school.'}, status=status.HTTP_400_BAD_REQUEST)
        # keep the order the admin gave, so the first listed child keeps their parent login
        order = {str(i): n for n, i in enumerate(ids)}
        students.sort(key=lambda s: order[str(s.pk)])
        parent, removed = link_siblings(students)
        if parent is None:
            return Response({'error': 'None of these students has a parent login yet. Make one first.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({'linked': len(students), 'separate_logins_removed': removed,
                         'sign_in_with': [s.student_profile.admission_no for s in students
                                          if getattr(s, 'student_profile', None)]})

    @action(detail=True, methods=['post'])
    def reset_password(self, request, pk=None):
        student = self.get_object()
        if not has_login(student):
            return Response({'error': 'No account exists for this student'}, status=status.HTTP_400_BAD_REQUEST)
        password = new_password()
        student.set_password(password)
        student.save()
        sp = getattr(student, 'student_profile', None)
        return Response({'admission_no': sp.admission_no if sp else None, 'email': student.email,
                         'password': password})

    @action(detail=True, methods=['post'])
    def reset_parent_password(self, request, pk=None):
        """A new password for this child's parent, making the parent account if there is none."""
        student = self.get_object()
        password = parent_login(student, reset=True)
        if not password:
            return Response({'error': 'This student has no admission number yet.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({'admission_no': student.student_profile.admission_no,
                         'parent_password': password})

    @action(detail=True, methods=['post'])
    def sign_out_everywhere(self, request, pk=None):
        """Sign the student out of every device. Use it when a device is lost or dead during an
        exam, or when someone else may be using the account. The student can sign in again at once.

        Any teacher in the school may release any student: a broken phone cannot wait for the
        form teacher, so this one action looks past the class roster. Other schools stay out.
        """
        students = User.objects.filter(pk=pk, role='student')
        if request.user.role != 'super_admin':
            students = students.filter(school=request.user.school)
        student = students.first()
        if student is None:
            return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)
        end_session(student)
        return Response({'signed_out': True})

    @action(detail=True, methods=['get'])
    def timeline(self, request, pk=None):
        student = self.get_object()
        from apps.attendance.models import Attendance
        from apps.exams import cbt
        from apps.exams.models import ExamSession
        from apps.fees.models import FeeInvoice
        from apps.grades.models import Grade

        # Each role gets only its part of the story. Families also get only what is released.
        role = request.user.role
        family = role == 'student'
        academic = role in STAFF_WRITE_ROLES or family
        money = role in ADMIN_ROLES or role == 'bursary' or family
        events = []

        if academic:
            for att in Attendance.objects.filter(student=student).order_by('-date')[:20]:
                events.append({
                    'type': 'attendance',
                    'date': att.date.isoformat() if att.date else None,
                    'title': f'Attendance: {att.status}',
                    'description': f'Marked as {att.status} on {att.date}',
                })

            sessions = ExamSession.objects.filter(student=student).select_related('exam')
            for ses in sessions.order_by('-submitted_at')[:20]:
                if ses.submitted_at:
                    shown = not family or cbt.results_visible(ses.exam)
                    events.append({
                        'type': 'exam',
                        'date': ses.submitted_at.isoformat(),
                        'title': f'Exam: {ses.exam.title}',
                        'description': f'Score: {ses.score}/{ses.total_marks}' if shown else 'Submitted',
                    })

            grades = Grade.objects.filter(student=student).select_related('subject')
            if family:
                grades = grades.filter(results_status='approved')
            for g in grades.order_by('-created_at')[:20]:
                total = 'no marks yet' if g.total is None else f'{g.total.normalize():f}'
                events.append({
                    'type': 'grade',
                    'date': g.created_at.isoformat() if g.created_at else None,
                    'title': f'Grade: {g.subject.name if g.subject else "Subject"}',
                    'description': f'Total: {total} ({g.grade or "-"})',
                })

        if money:
            for inv in FeeInvoice.objects.filter(student=student).order_by('-created_at')[:20]:
                events.append({
                    'type': 'fee',
                    'date': inv.created_at.isoformat(),
                    'title': f'Fee: {inv.fee_item.name if inv.fee_item else "Invoice"}',
                    'description': f'₦{inv.amount_paid:,.2f} paid of ₦{inv.amount_due:,.2f}',
                })

        events.sort(key=lambda e: e['date'] or '', reverse=True)
        return Response(events[:50])

    def destroy(self, request, *args, **kwargs):
        """A student with records is archived: nothing is lost and they cannot sign in."""
        student = self.get_object()
        if not person_has_history(student):
            self.perform_destroy(student)
            return Response(status=status.HTTP_204_NO_CONTENT)
        with transaction.atomic():
            archive_student(student)
            self._log_activity(student, 'archived')
        return Response({'archived': True,
                         'detail': 'This student has records, so they were archived and cannot sign in. '
                                   'Nothing was deleted.'})

    def perform_create(self, serializer):
        school = self.request.user.school
        user = self.request.user
        # A form teacher adds students to their own class, never another teacher's.
        if user.role == 'teacher':
            from apps.classes.models import Class
            class_id = (getattr(serializer, 'initial_data', {}) or {}).get('class_group')
            if not class_id:
                raise PermissionDenied('Choose one of your classes for this student.')
            if not Class.objects.filter(pk=class_id, school=school, form_teacher=user).exists():
                raise PermissionDenied('You can only add students to your own class.')
        with transaction.atomic():
            check_capacity(school, 1)
            user = serializer.save(role='student', school=school)
        self._log_activity(user, 'created')
        return user

    def perform_update(self, serializer):
        # Bringing a student back into the active roll takes a place like a new one does.
        student = serializer.instance
        profile = getattr(student, 'student_profile', None)
        new_status = (getattr(serializer, 'initial_data', {}) or {}).get('student_status')
        with transaction.atomic():
            if profile is not None and new_status == 'active' and profile.student_status != 'active':
                check_capacity(student.school, 1)
            return super().perform_update(serializer)
