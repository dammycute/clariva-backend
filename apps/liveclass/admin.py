from django.contrib import admin

from .models import LiveClass, LiveClassAttendance


@admin.register(LiveClass)
class LiveClassAdmin(admin.ModelAdmin):
    list_display = ('title', 'school', 'batch', 'tutor', 'starts_at', 'status', 'started_at', 'ended_at')
    list_filter = ('status',)
    raw_id_fields = ('batch', 'tutor')


@admin.register(LiveClassAttendance)
class LiveClassAttendanceAdmin(admin.ModelAdmin):
    list_display = ('live_class', 'user', 'first_joined_at', 'seconds')
    raw_id_fields = ('live_class', 'user')
