import secrets
import string

from django.utils import timezone

from django.db import transaction
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from apps.mixins import SchoolFilterMixin
from apps.permissions import ADMIN_ROLES
from apps.accounts.access_status import end_all_sign_ins
from apps.accounts.models import User
from apps.history import archive_staff, person_has_history
from apps.accounts.ranks import require_may_manage, require_not_last_school_admin
from apps.messaging import events
from apps.messaging.links import create_set_password_token, set_password_link
from apps.messaging.send import can_receive_email
from . import importing
from .serializers import StaffSerializer
from .permissions import IsSchoolAdminRole


def _platform_domain():
    from django.conf import settings
    return (getattr(settings, 'PLATFORM_DOMAIN', '') or 'clarriva.com').strip()


class StaffViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    queryset = User.objects.filter(
        role__in=('principal', 'teacher', 'bursary', 'school_admin', 'admin_officer')
    ).select_related('teacher_profile', 'staff_profile').prefetch_related('class_set').all()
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
        """``check_only`` lists who would be made. Otherwise every row is saved, or none."""
        rows, errors, warnings = importing.read_file(request.user, request.data.get('csv'))
        check_only = str(request.data.get('check_only', '')).lower() in ('true', '1')
        credentials = []
        if not errors and not check_only:
            credentials = importing.create_all(request.user.school, rows)
        return Response({'created': len(credentials), 'errors': errors, 'warnings': warnings,
                         'ready': importing.describe(rows), 'credentials': credentials})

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
        events.safely(events.password_reset_by_other, user, request.user,
                      key=f'reset-by-other:{user.pk}:{timezone.now().isoformat()}')            # A5
        return Response({'email': user.email, 'password': password}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def invite(self, request, pk=None):
        """Email a staff member a single-use link to choose their own password (A6). They need a real email
        address: the ones the system makes cannot receive mail. If the email cannot go out, the link is shown
        once so it can be handed over. Never a password."""
        user = self.get_object()
        require_may_manage(request.user, user.role)
        if not (user.email and can_receive_email(user.email)):
            return Response({'error': 'This person has no real email address, so there is nobody to write to. '
                                      'Add their email first, or give them a new password instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
        token = create_set_password_token(user, 'invite')
        sent = events.safely(events.staff_invited, user, request.user, token)
        body = {'sent': bool(sent), 'email': user.email}
        if not sent:
            body['link'] = set_password_link(user, token)
        return Response(body)
