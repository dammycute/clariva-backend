import re

from django.conf import settings
from rest_framework import serializers
from apps.permissions import ADMIN_ROLES
from .models import School, GradingConfig, DEFAULT_GRADE_BOUNDARIES

# Names that can never belong to a school: they are the product's own addresses.
RESERVED_SUBDOMAINS = {
    'www', 'app', 'api', 'admin', 'portal', 'dashboard', 'login', 'signup',
    'mail', 'smtp', 'ftp', 'cdn', 'static', 'assets', 'docs', 'help', 'support',
    'status', 'billing', 'pay', 'payments', 'school', 'schools', 'clariva', 'clarriva',
    'test', 'api-test', 'staging', 'dev',
    # Tutorial centres' front page, and names we may use for it.
    'tms', 'centres', 'centre', 'prep',
}

# What a school's own admins may change. Billing, status, the address, the state (which decides the billing
# calendar) and the school type (which decides the price: school or tutorial centre) stay with the platform admin.
SCHOOL_ADMIN_EDITABLE = {
    'name', 'logo_url', 'accent_color', 'address', 'lga', 'proprietor_name',
    'proprietor_phone', 'current_term', 'current_academic_year', 'single_device_students', 'message_settings',
    'session_auto', 'session_offset',
}


def clean_subdomain(value, exclude_pk=None):
    """A subdomain is one DNS label: lowercase letters, digits and dashes, not reserved, not taken."""
    clean = re.sub(r'[^a-z0-9-]+', '-', str(value or '').strip().lower()).strip('-')[:50].strip('-')
    if not clean:
        raise serializers.ValidationError('Choose a short name for the school address, such as queens-college.')
    if clean in RESERVED_SUBDOMAINS:
        raise serializers.ValidationError('That name is reserved. Choose another.')
    if School.objects.filter(subdomain__iexact=clean).exclude(pk=exclude_pk).exists():
        raise serializers.ValidationError('This subdomain is already taken.')
    return clean


class GradingConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = GradingConfig
        fields = '__all__'
        read_only_fields = ('school',)


# Owner contact and platform billing: for the people who run the school, not everyone in it.
LEADERS_ONLY_FIELDS = (
    'proprietor_name', 'proprietor_phone', 'plan', 'trial_ends_at', 'paid_blocks', 'access_until',
    'declared_students',
)


class SchoolSerializer(serializers.ModelSerializer):
    grading_config = GradingConfigSerializer(read_only=True)
    portal_url = serializers.SerializerMethodField()

    class Meta:
        model = School
        fields = '__all__'

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get('request')
        if request is not None and getattr(request.user, 'role', None) != 'super_admin':
            # The settings page sends the whole record back, so other fields are ignored, not refused.
            for name, field in fields.items():
                if name not in SCHOOL_ADMIN_EDITABLE:
                    field.read_only = True
                    field.required = False
                    field.validators = []
        return fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        if request is not None and getattr(request.user, 'role', None) not in ADMIN_ROLES:
            for name in LEADERS_ONLY_FIELDS:
                data.pop(name, None)
        return data

    def validate_school_type(self, value):
        from apps.billing.services import type_change_error
        problem = type_change_error(self.instance, value)
        if problem:
            raise serializers.ValidationError(problem)
        return value

    def validate_session_offset(self, value):
        if not -12 <= value <= 12:
            raise serializers.ValidationError('Move by up to 12 terms either way.')
        return value

    def validate_message_settings(self, value):
        """Only the three known switches, each on or off. Nothing else is stored."""
        if not isinstance(value, dict):
            raise serializers.ValidationError('Send the message switches as a list of on or off values.')
        clean = {}
        for key in ('school_life', 'fees', 'sms'):
            if key in value:
                clean[key] = bool(value[key]) if isinstance(value[key], bool) else str(value[key]).lower() == 'true'
        return clean

    def get_portal_url(self, obj):
        domain = (getattr(settings, 'PLATFORM_DOMAIN', '') or '').strip()
        return f'https://{obj.subdomain}.{domain}' if domain and obj.subdomain else ''

    def validate_current_academic_year(self, value):
        """One shape for every screen: 2026/2027, the second year one after the first."""
        text = str(value or '').strip()
        if self.instance is not None and text == self.instance.current_academic_year:
            return text                               # an older value that is not being changed
        match = re.fullmatch(r'(\d{4})/(\d{4})', text)
        if not match or int(match.group(2)) != int(match.group(1)) + 1:
            raise serializers.ValidationError('Write the academic year like 2026/2027.')
        return text

    def validate_subdomain(self, value):
        if self.instance is not None and value == self.instance.subdomain:
            return value                              # an older address that is not being changed
        return clean_subdomain(value, exclude_pk=getattr(self.instance, 'pk', None))
