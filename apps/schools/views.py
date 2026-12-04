import secrets
import string

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes, action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from apps.accounts.access_status import end_all_sign_ins
from apps.accounts.models import User
from apps.accounts.throttling import PublicAddressThrottle
from apps.audit.models import ActivityLog
from apps.staff.permissions import IsSchoolAdminOnly, IsSchoolAdminRole
from . import storage
from .backup import collect, encrypt, MIN_PASSPHRASE
from .backup_jobs import make_backup
from apps.classes.levels import SECTIONS
from apps.background import after_response
from apps.messaging import events
from .grading import check_scale, grading_for, section_of
from .models import School, GradingConfig, SectionGrading, DEFAULT_GRADE_BOUNDARIES, DEFAULT_COMPONENTS
from .serializers import SchoolSerializer, GradingConfigSerializer
from .analytics import get_summary


class IsSuperAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return (
            request.user
            and request.user.is_authenticated
            and request.user.role == 'super_admin'
        )


# --------------------------------------------------------------- the school's own address

def _host_only(request):
    """The bare host the browser used, without the port."""
    return (request.get_host() or '').split(':')[0].strip().lower()


def base_domain(host=''):
    """The domain the product runs on: from settings, or worked out from the host.

    A deployment at app.clarriva.com answers with clarriva.com, so the subdomain it builds
    is the one that will actually resolve.
    """
    host = (host or '').split(':')[0].lower()
    # Development first: every *.localhost address already points at this computer.
    if host and (host in ('localhost', '127.0.0.1') or host.endswith('.localhost')):
        return 'localhost'
    configured = (getattr(settings, 'PLATFORM_DOMAIN', '') or '').strip().lower()
    if configured:
        return configured
    if not host:
        return ''
    parts = host.split('.')
    if len(parts) > 2 and parts[0] in ('www', 'app', 'portal', 'admin', 'api', 'school'):
        parts = parts[1:]
    return '.'.join(parts)


def subdomain_from_host(host, base):
    """'queens.clarriva.com' with base 'clarriva.com' gives 'queens'; the bare domain gives ''."""
    host = (host or '').split(':')[0].lower()
    base = (base or '').lower()
    if not host or not base or host == base:
        return ''
    if host.endswith('.' + base):
        sub = host[: -(len(base) + 1)]
        return sub if sub and '.' not in sub else ''
    return ''


def portal_url_for(school, base):
    """The address this school's portal lives at, or '' when no domain is known."""
    if not base or not school.subdomain:
        return ''
    scheme = 'http' if base == 'localhost' or base.endswith('.localhost') else 'https'
    return f'{scheme}://{school.subdomain}.{base}'


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([PublicAddressThrottle])
def school_by_domain(request):
    """Which school owns the address the browser is on.

    The web app asks this on a school's subdomain so the sign-in page can carry that
    school's name and colours, and send the subdomain back with the login.
    """
    # The browser tells us the address it is on: the API usually answers on another host.
    host = (request.query_params.get('host') or _host_only(request) or '')
    host = host.split(':')[0].strip().lower()
    base = base_domain(host)
    sub = subdomain_from_host(host, base)
    if not sub:
        return Response({'found': False, 'subdomain': None, 'base_domain': base, 'school': None})
    school = School.objects.filter(subdomain__iexact=sub).first()
    if school is None:
        return Response({'found': False, 'subdomain': sub, 'base_domain': base, 'school': None})
    return Response({
        'found': True,
        'subdomain': school.subdomain,
        'base_domain': base,
        'school': {
            'id': str(school.pk),
            'name': school.name,
            'subdomain': school.subdomain,
            'logo_url': school.logo_url,
            'accent_color': school.accent_color,
            'portal_url': portal_url_for(school, base),
        },
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_address(request):
    """The address this school's portal lives at, built from the domain the site runs on.

    The super admin asks for any school with ?school=<id>; a school admin gets its own.
    """
    if request.user.role == 'super_admin' and request.query_params.get('school'):
        school = School.objects.filter(pk=request.query_params['school']).first()
        if school is None:
            return Response({'error': 'School not found.'}, status=status.HTTP_404_NOT_FOUND)
    else:
        if not request.user.school_id:
            return Response({'error': 'No school is assigned to your account.'},
                            status=status.HTTP_400_BAD_REQUEST)
        school = request.user.school

    host = _host_only(request)
    base = base_domain(host)
    return Response({
        'base_domain': base,
        'current_host': host,
        'subdomain': school.subdomain,
        'url': portal_url_for(school, base),
        'wildcard_record': f'*.{base}' if base else '',
        'ready': bool(base and school.subdomain),
    })


class SchoolViewSet(viewsets.ModelViewSet):
    queryset = School.objects.all()
    serializer_class = SchoolSerializer
    permission_classes = (permissions.IsAuthenticated,)

    def get_queryset(self):
        user = self.request.user
        if not user.school_id:
            if user.is_superuser or user.role == 'super_admin':
                return School.objects.all()
            raise PermissionDenied(
                'No school is assigned to your account. Contact your administrator.'
            )
        if not user.is_superuser and user.role != 'super_admin':
            school = School.objects.get(pk=user.school_id)
            if school.status == 'suspended':
                raise PermissionDenied('This school account has been suspended.')
        return School.objects.filter(pk=user.school_id)

    def perform_destroy(self, instance):
        with transaction.atomic():          # a refused delete (apps.history) rolls back cleanly
            instance.delete()

    def perform_update(self, serializer):
        before = serializer.instance.status
        school = serializer.save()
        from .session import apply_auto_session
        apply_auto_session(school)               # an automatic school's term follows the date, not a typed value
        if before != school.status:
            if school.status == 'suspended':
                events.safely(events.school_suspended, school)                              # B13
            elif before == 'suspended':
                events.safely(events.school_restored, school)                               # B13R
        # Saving the term or year from the settings page is how the school confirms them (setup step 1).
        if any(k in self.request.data for k in ('current_term', 'current_academic_year')) \
                and not school.setup_marks.get('year_term'):
            school.setup_marks = {**school.setup_marks, 'year_term': True}
            school.save(update_fields=['setup_marks'])

    SETUP_MARKS = ('year_term', 'grading', 'handout')

    @action(detail=True, methods=['get'])
    def setup_status(self, request, pk=None):
        """The setup checklist, worked out from the school's real records. Counts only, no personal details."""
        from .setup import setup_steps
        return Response({'steps': setup_steps(self.get_object())})

    @action(detail=True, methods=['post'])
    def setup_mark(self, request, pk=None):
        """Tick a setup step that cannot be worked out from data: year_term, grading or handout."""
        school = self.get_object()
        step = request.data.get('step')
        if step not in self.SETUP_MARKS:
            return Response({'error': 'That step cannot be ticked by hand.'}, status=status.HTTP_400_BAD_REQUEST)
        school.setup_marks = {**(school.setup_marks or {}), step: True}
        school.save(update_fields=['setup_marks'])
        return Response({'marked': step})

    def get_permissions(self):
        if self.action in ('destroy', 'create'):
            return [permissions.IsAuthenticated(), IsSuperAdmin()]
        if self.action in ('update', 'partial_update'):
            # School admins reach only their own school (get_queryset), and only the safe
            # fields (SchoolSerializer.get_fields).
            return [permissions.IsAuthenticated(), IsSchoolAdminRole()]
        if self.action in ('analytics', 'setup_status', 'setup_mark'):
            return [permissions.IsAuthenticated(), IsSchoolAdminRole()]
        if self.action in ('backup', 'backup_status'):
            return [permissions.IsAuthenticated(), IsSchoolAdminOnly()]
        if self.action == 'grading' and self.request.method in ('PUT', 'PATCH', 'DELETE'):
            return [permissions.IsAuthenticated(), IsSchoolAdminRole()]
        return [permissions.IsAuthenticated()]

    @action(detail=True, methods=['get'])
    def analytics(self, request, pk=None):
        school = self.get_object()
        data = get_summary(school.id)
        data['school_name'] = school.name
        data['current_term'] = school.current_term
        data['current_academic_year'] = school.current_academic_year
        return Response(data)

    @action(detail=True, methods=['get', 'put', 'patch', 'delete'])
    def grading(self, request, pk=None):
        """The school's grading. `?section=primary` is one section's scale (saved with PUT or
        PATCH, put back to the starting scale with DELETE); `?year_group=Primary 2` is the scale
        that year group is marked with. Without either it is the school default, as before."""
        school = self.get_object()
        section = request.query_params.get('section')
        year_group = request.query_params.get('year_group')

        if section or year_group or request.method == 'DELETE':
            return self._section_grading(request, school, section, year_group)

        config, _ = GradingConfig.objects.get_or_create(
            school=school,
            defaults={'grade_boundaries': DEFAULT_GRADE_BOUNDARIES, 'components': DEFAULT_COMPONENTS},
        )

        if request.method == 'GET':
            return Response(GradingConfigSerializer(config).data)

        serializer = GradingConfigSerializer(config, data=request.data, partial=request.method == 'PATCH')
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    @staticmethod
    def _scale_payload(scale, section):
        return {
            'section': section,
            'is_custom': isinstance(scale, SectionGrading) and not scale._state.adding,
            'components': scale.components,
            'grade_boundaries': scale.grade_boundaries,
            'total_possible': scale.total_possible,
        }

    def _section_grading(self, request, school, section, year_group):
        if year_group and not section:
            if request.method != 'GET':
                return Response({'error': 'Choose a section to change.'}, status=status.HTTP_400_BAD_REQUEST)
            section = section_of(school.id, year_group)
            return Response(self._scale_payload(grading_for(school.id, year_group), section))

        if section not in SECTIONS:
            return Response({'error': 'Choose Early years, Primary, Junior secondary or Senior secondary.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if request.method == 'GET':
            return Response(self._scale_payload(grading_for(school.id, section=section), section))

        saved = SectionGrading.objects.filter(school=school, section=section)
        if request.method == 'DELETE':
            saved.delete()
            return Response(self._scale_payload(grading_for(school.id, section=section), section))

        current = grading_for(school.id, section=section)
        components = request.data.get('components', current.components if request.method == 'PATCH' else None)
        boundaries = request.data.get('grade_boundaries',
                                      current.grade_boundaries if request.method == 'PATCH' else None)
        problems = check_scale(components, boundaries)
        if problems:
            return Response({'error': problems[0], 'errors': problems}, status=status.HTTP_400_BAD_REQUEST)
        boundaries = sorted(boundaries, key=lambda b: b['min_pct'], reverse=True)
        row, _ = SectionGrading.objects.update_or_create(
            school=school, section=section,
            defaults={'components': components, 'grade_boundaries': boundaries})
        return Response(self._scale_payload(row, section))

    @action(detail=True, methods=['post'])
    def reset_owner_password(self, request, pk=None):
        """The platform admin gives a locked-out school admin a new one-time password.

        The admin's email must be typed to confirm who is being reset. The new password is
        shown once, must be replaced at the next sign-in, and old sign-ins are ended.
        """
        if request.user.role != 'super_admin':
            raise PermissionDenied('Only the platform admin can reset a school admin password.')
        school = self.get_object()
        email = str(request.data.get('email') or '').strip().lower()
        owner = User.objects.filter(school=school, role='school_admin',
                                    email__iexact=email).first() if email else None
        if owner is None:
            return Response({'error': 'No school admin of this school has that email address.'},
                            status=status.HTTP_404_NOT_FOUND)
        password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12))
        owner.set_password(password)
        owner.must_change_password = True
        owner.save(update_fields=['password', 'must_change_password'])
        end_all_sign_ins(owner)
        events.safely(events.password_reset_by_other, owner, request.user,
                      key=f'owner-reset:{owner.pk}:{timezone.now().isoformat()}')                  # A5
        return Response({'email': owner.email, 'password': password})

    def _backup_school(self, request, data):
        """The school a backup is for, or a Response to return when it cannot be."""
        user = request.user
        if user.role == 'super_admin':
            requested = (data.get('school_id') or request.query_params.get('school_id')
                         or user.school_id)
            if not requested:
                return Response({'error': 'school_id is required for a platform admin.'},
                                status=status.HTTP_400_BAD_REQUEST)
            try:
                school = School.objects.filter(pk=requested).first()
            except (ValidationError, ValueError):
                school = None
            if school is None:
                return Response({'error': 'School not found'}, status=status.HTTP_404_NOT_FOUND)
        else:
            if not user.school_id:
                return Response({'error': 'No school assigned'},
                                status=status.HTTP_400_BAD_REQUEST)
            school = School.objects.filter(pk=user.school_id).first()
            if school is None:
                return Response({'error': 'No school assigned'},
                                status=status.HTTP_400_BAD_REQUEST)

        if school.status == 'suspended':
            raise PermissionDenied('This school account has been suspended.')
        return school

    def _log_backup(self, request, school):
        user = request.user
        ActivityLog.objects.create(
            school_id=school.id,
            user=user,
            action='exported',
            model_name='School',
            object_id=str(school.id),
            object_repr='Encrypted backup export',
            ip_address=request.META.get('REMOTE_ADDR', '')[:45],
        )
        events.safely(events.backup_downloaded, school, user)                               # D3

    @action(detail=False, methods=['get'], url_path='backup-status')
    def backup_status(self, request):
        """How a background backup is going. When it is done, a link that works for fifteen minutes."""
        from .models import BackupFile
        school = self._backup_school(request, request.query_params)
        if isinstance(school, Response):
            return school
        try:
            row = BackupFile.objects.filter(school=school, pk=request.query_params.get('id')).first()
        except (ValidationError, ValueError):
            row = None
        if row is None:
            return Response({'error': 'Backup not found'}, status=status.HTTP_404_NOT_FOUND)
        out = {'id': str(row.pk), 'status': row.status, 'reason': row.reason}
        if row.status == 'done':
            filename = f'clarriva-backup-{school.subdomain or school.id}-{row.created_at:%Y-%m-%d}.json'
            out['url'] = storage.link(row.object_key, filename)
            out['expires_in'] = storage.LINK_SECONDS
        return Response(out)

    @action(detail=False, methods=['post'])
    def backup(self, request):
        """Download an encrypted, allow-listed copy of one school's records.

        It is a POST, not a GET, so the passphrase is not left in a URL or a server
        access log. The file is useless without the passphrase, and the allow-list in
        ``apps.schools.backup`` keeps out passwords, payment references and platform
        billing.
        """
        data = request.data if hasattr(request.data, 'get') else {}
        passphrase = str(data.get('passphrase') or '').strip()
        if len(passphrase) < MIN_PASSPHRASE:
            return Response(
                {'error': f'Choose a backup passphrase of at least {MIN_PASSPHRASE} characters.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        school = self._backup_school(request, data)
        if isinstance(school, Response):
            return school

        if storage.configured():
            # In the background: the file is made by the worker and kept in the bucket for a week.
            from .models import BackupFile
            row = BackupFile.objects.create(school=school, requested_by=request.user, sealed_passphrase=passphrase)
            after_response(make_backup, str(row.pk))
            self._log_backup(request, school)
            return Response({'id': str(row.pk), 'status': row.status}, status=status.HTTP_202_ACCEPTED)

        wrapper = encrypt(collect(school.id), passphrase)

        self._log_backup(request, school)

        filename = f'clarriva-backup-{school.subdomain or school.id}-{timezone.now():%Y-%m-%d}.json'
        response = Response(wrapper)
        response['Content-Disposition'] = content_disposition_header(True, filename)
        return response

    @action(detail=False, methods=['post'])
    def restore(self, request):
        """Restore is switched off for every role.

        The old endpoint let a school admin create a platform admin account from a
        pasted file. It is refused here, on the server, not only hidden in the
        website. A safe restore needs its own design: an allow-list of fields, no
        password hashes, and a proven trial into an empty database.
        """
        return Response(
            {'error': 'Restore is switched off. A safe restore has not been built yet. '
                      'Ask the platform team to restore from a database backup.'},
            status=status.HTTP_403_FORBIDDEN,
        )


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated, IsSuperAdmin])
def setup_overview(request):
    """How far each recent school has got with setup, so the platform team can help the ones that stopped.
    Counts only. A school is "stuck" when it is over a week old and fewer than 8 of the 10 steps are done."""
    from datetime import timedelta
    from django.utils import timezone
    from django.db.models import Count
    from apps.students.models import StudentProfile
    from .setup import setup_steps
    now = timezone.now()
    rows = []
    schools = list(School.objects.filter(status='active').order_by('-created_at')[:60])
    counts = dict(StudentProfile.objects.filter(school__in=schools).values_list('school').annotate(n=Count('id')))
    for school in schools:
        steps = setup_steps(school)
        done = sum(1 for st in steps if st['done'])
        first_open = next((st['id'] for st in steps if not st['done']), None)
        age_days = (now - school.created_at).days if school.created_at else 0
        rows.append({
            'id': str(school.id), 'name': school.name, 'subdomain': school.subdomain, 'age_days': age_days,
            'done': done, 'total': len(steps), 'next_step': first_open,
            'students': counts.get(school.id, 0),
            'stuck': age_days >= 7 and done < 8,
        })
    rows.sort(key=lambda r: (not r['stuck'], r['done']))
    return Response(rows)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated, IsSuperAdmin])
def system_stats(request):
    from apps.accounts.models import User
    from apps.students.models import StudentProfile
    from apps.staff.models import TeacherProfile, StaffProfile
    from apps.classes.models import Class
    from apps.fees.models import FeeInvoice
    from apps.exams.models import Subject
    from apps.attendance.models import Attendance
    from django.db.models import Sum, Count, Q

    schools = School.objects.all()
    total_schools = schools.count()
    active_schools = schools.filter(status='active').count()
    suspended_schools = schools.filter(status='suspended').count()

    total_students = StudentProfile.objects.count()
    active_students = StudentProfile.objects.filter(student_status='active').count()

    total_staff = TeacherProfile.objects.count() + StaffProfile.objects.count()
    total_classes = Class.objects.count()
    total_subjects = Subject.objects.count()

    fee_agg = FeeInvoice.objects.aggregate(
        total_due=Sum('amount_due'),
        total_paid=Sum('amount_paid'),
    )
    total_due = float(fee_agg['total_due'] or 0)
    total_paid = float(fee_agg['total_paid'] or 0)

    total_attendance = Attendance.objects.count()
    present_count = Attendance.objects.filter(status='present').count()

    recent_schools = list(schools.order_by('-created_at').values(
        'id', 'name', 'subdomain', 'status', 'plan', 'current_academic_year', 'created_at'
    )[:10])
    for s in recent_schools:
        s['id'] = str(s['id'])
        s['created_at'] = s['created_at'].isoformat() if s['created_at'] else None
        s['student_count'] = StudentProfile.objects.filter(school_id=s['id']).count()

    return Response({
        'total_schools': total_schools,
        'active_schools': active_schools,
        'suspended_schools': suspended_schools,
        'total_students': total_students,
        'active_students': active_students,
        'total_staff': total_staff,
        'total_classes': total_classes,
        'total_subjects': total_subjects,
        'fees': {
            'total_due': total_due,
            'total_paid': total_paid,
            'outstanding': total_due - total_paid,
        },
        'attendance': {
            'total': total_attendance,
            'present': present_count,
            'rate': round(present_count / total_attendance * 100, 1) if total_attendance > 0 else 0,
        },
        'recent_schools': recent_schools,
    })
