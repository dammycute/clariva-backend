from django.db import models, transaction
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.pagination import PageNumberPagination
from apps.audit.models import ActivityLog
from apps.schools.models import School
from apps.permissions import RoleWritePermission
from apps.same_school import check_same_school


class CustomPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 500


def in_a_fixed_order(qs):
    """Pages of an unordered list can repeat or miss rows. Oldest first when the model keeps a time."""
    if qs.ordered:
        return qs
    fields = {f.name for f in qs.model._meta.fields}
    first = next((n for n in ('created_at', 'marked_at', 'generated_at') if n in fields), None)
    return qs.order_by(*([first] if first else []), 'pk')


class SchoolFilterMixin:
    """Auto-filter queryset by request.user.school and set school on create.

    Also gates writes by role via `write_roles` (default: admin roles).
    """

    permission_classes = (IsAuthenticated, RoleWritePermission)

    def get_serializer(self, *args, **kwargs):
        serializer = super().get_serializer(*args, **kwargs)
        if 'data' not in kwargs and len(args) < 2:
            return serializer                    # reading only
        # Every write: related records must belong to the same school (apps.same_school).
        validate = serializer.run_validation

        def run_validation(*a, **kw):
            value = validate(*a, **kw)
            record = serializer.instance
            school_id = getattr(record, 'school_id', None) or self.request.user.school_id
            check_same_school(value, school_id)
            return value

        serializer.run_validation = run_validation
        return serializer

    def get_queryset(self):
        user = self.request.user
        if not user.school_id:
            if user.is_superuser or user.role == 'super_admin':
                return in_a_fixed_order(self.queryset.all())
            raise PermissionDenied(
                'No school is assigned to your account. Contact your administrator.'
            )
        if not user.is_superuser and user.role != 'super_admin':
            school = School.objects.get(pk=user.school_id)
            if school.status == 'suspended':
                raise PermissionDenied('This school account has been suspended.')
        return in_a_fixed_order(self.queryset.filter(school=user.school))

    def perform_create(self, serializer):
        instance = serializer.save(school=self.request.user.school)
        self._log_activity(instance, 'created')
        return instance

    def perform_update(self, serializer):
        instance = serializer.save()
        self._log_activity(instance, 'updated')
        return instance

    def perform_destroy(self, instance):
        # Together: a delete that is refused (apps.history) must not be logged as done.
        with transaction.atomic():
            self._log_activity(instance, 'deleted')
            return super().perform_destroy(instance)

    def _log_activity(self, instance, action):
        if not self.request.user or not self.request.user.is_authenticated:
            return
        ActivityLog.objects.create(
            school=getattr(self.request.user, 'school', None),
            user=self.request.user,
            action=action,
            model_name=type(instance).__name__,
            object_id=str(instance.pk),
            object_repr=str(instance)[:255],
            ip_address=self.request.META.get('REMOTE_ADDR', '')[:45],
        )
