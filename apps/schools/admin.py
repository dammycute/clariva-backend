from django import forms
from django.contrib import admin
from .models import School, GradingConfig


class SchoolAdminForm(forms.ModelForm):
    class Meta:
        model = School
        fields = '__all__'

    def clean_school_type(self):
        from apps.billing.services import type_change_error
        value = self.cleaned_data.get('school_type')
        problem = type_change_error(self.instance, value)
        if problem:
            raise forms.ValidationError(problem)
        return value


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    form = SchoolAdminForm
    list_display = ('name', 'subdomain', 'school_type', 'state', 'lga', 'current_term', 'current_academic_year', 'plan', 'status')
    search_fields = ('name', 'subdomain', 'proprietor_name')
    list_filter = ('plan', 'status', 'school_type', 'state')


@admin.register(GradingConfig)
class GradingConfigAdmin(admin.ModelAdmin):
    list_display = ('school',)
    search_fields = ('school__name',)
    list_filter = ('school',)
