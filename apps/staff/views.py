import uuid
import secrets
import string
from datetime import datetime

from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from apps.mixins import SchoolFilterMixin
from apps.permissions import ADMIN_ROLES
from apps.accounts.access_status import end_all_sign_ins
from apps.accounts.models import User
from apps.history import archive_staff, person_has_history
from apps.accounts.ranks import require_may_manage, require_not_last_school_admin
from .models import TeacherProfile, StaffProfile
from .serializers import StaffSerializer
from .permissions import IsSchoolAdminRole


def _platform_domain():
    from django.conf import settings
    return (getattr(settings, 'PLATFORM_DOMAIN', '') or 'clarriva.com').strip()


def _as_date(value):
    """A date from a CSV cell, or None. A bad cell never fails the whole import."""
    if not value:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


class StaffViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = User.objects.filter(
        role__in=('principal', 'teacher', 'bursary', 'school_admin', 'admin_officer')
    ).select_related('teacher_profile', 'staff_profile').all()
    serializer_class = StaffSerializer
    read_roles = ADMIN_ROLES

    def get_permissions(self):
        admin_only = {'create_account', 'import_csv'}
        if self.action in admin_only:
            return [IsSchoolAdminRole()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset().filter(
            role__in=('principal', 'teacher', 'bursary', 'school_admin', 'admin_officer')
        )
        role = self.request.query_params.get('role')
        search = self.request.query_params.get('search')
        if role:
            qs = qs.filter(role=role)
        if search:
            qs = qs.filter(first_name__icontains=search) | qs.filter(
                last_name__icontains=search)
        return qs

    # Changing or removing an account needs a higher rank than the account (apps.accounts.ranks).
    def perform_update(self, serializer):
        target = serializer.instance
        require_may_manage(self.request.user, target.role)
        if str(serializer.initial_data.get('status') or '').strip().lower() == 'inactive':
            require_not_last_school_admin(target)
        return super().perform_update(serializer)

    def destroy(self, request, *args, **kwargs):
        """A staff member with records is archived: nothing is lost and they cannot sign in."""
        person = self.get_object()
        require_may_manage(request.user, person.role)
        require_not_last_school_admin(person)
        if not person_has_history(person):
            self.perform_destroy(person)
            return Response(status=status.HTTP_204_NO_CONTENT)
        with transaction.atomic():
            archive_staff(person)
            self._log_activity(person, 'archived')
        return Response({'archived': True,
                         'detail': 'This person has records, so they were made inactive and cannot '
                                   'sign in. Nothing was deleted.'})

    @action(detail=False, methods=['post'])
    def import_csv(self, request):
        import csv, io
        csv_data = request.data.get('csv', '')
        reader = csv.DictReader(io.StringIO(csv_data))
        created, errors, credentials = 0, [], []
        school = getattr(request.user, 'school', None)
        for i, row in enumerate(reader, start=2):
            first_name = row.get('first_name', '').strip()
            last_name = row.get('last_name', '').strip()
            if not first_name or not last_name:
                errors.append(f'Row {i}: missing first_name or last_name')
                continue
            email = row.get('email', '').strip().lower()
            if not email:
                errors.append(f'Row {i}: email is required')
                continue
            if User.objects.filter(email__iexact=email).exists():
                errors.append(f'Row {i}: {email} already has an account')
                continue
            try:
                username = f'staff_{uuid.uuid4().hex[:12]}'
                raw_role = (row.get('role') or 'Teacher').strip()
                profile_role = StaffSerializer._map_role(raw_role)
                require_may_manage(request.user, profile_role)
                # Every imported teacher leaves with a working login.
                password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
                joined = _as_date(row.get('date_joined', '').strip())
                user = User.objects.create_user(
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    phone=row.get('phone', '').strip() or '',
                    role=profile_role,
                    school=school,
                    password=password,
                )
                user.must_change_password = True
                user.save(update_fields=['must_change_password'])
                if profile_role == 'teacher':
                    TeacherProfile.objects.create(
                        user=user,
                        school=school,
                        qualification=row.get('qualification', '').strip() or None,
                        subjects=row.get('subjects', '').strip(),
                        date_joined=joined,
                        status='active',
                    )
                else:
                    StaffProfile.objects.create(
                        user=user,
                        school=school,
                        designation=row.get('designation', raw_role),
                        qualification=row.get('qualification', '').strip() or None,
                        subjects=row.get('subjects', '').strip(),
                        date_joined=joined,
                        status='active',
                    )
                created += 1
                credentials.append({
                    'name': f'{first_name} {last_name}'.strip(),
                    'email': email,
                    'password': password,
                    'role': user.get_role_display(),
                })
            except APIException as e:
                detail = e.detail
                if isinstance(detail, dict):
                    detail = ' '.join(str(v[0] if isinstance(v, list) else v) for v in detail.values())
                elif isinstance(detail, list):
                    detail = ' '.join(str(v) for v in detail)
                errors.append(f'Row {i}: {detail}')
            except Exception as e:
                errors.append(f'Row {i}: {str(e)}')
        return Response({'created': created, 'errors': errors, 'credentials': credentials})

    @action(detail=True, methods=['post'])
    def create_account(self, request, pk=None):
        user = self.get_object()
        require_may_manage(request.user, user.role)
        if not user.email:
            name_part = user.username or f'staff{user.id}'
            user.email = f'{name_part}@{user.school.subdomain}.{_platform_domain()}'
        password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
        user.set_password(password)
        # The person who reset it saw this password, so it must be replaced at the next sign-in,
        # and whoever was signed in with the old one is signed out.
        user.must_change_password = True
        user.save()
        end_all_sign_ins(user)
        return Response({'email': user.email, 'password': password}, status=status.HTTP_201_CREATED)
