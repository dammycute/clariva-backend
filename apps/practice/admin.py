from django.contrib import admin

from .models import BankQuestion, QuestionReport


@admin.register(BankQuestion)
class BankQuestionAdmin(admin.ModelAdmin):
    """The review step: held-back questions are drafts with a `problem`; fix and publish them here."""
    list_display = ('__str__', 'topic', 'answer', 'status', 'problem', 'school')
    list_filter = ('status', 'exam', 'subject', 'year')
    search_fields = ('text', 'topic', 'problem')
    actions = ('publish',)

    @admin.action(description='Publish (clears the problem note)')
    def publish(self, request, queryset):
        queryset.update(status=BankQuestion.PUBLISHED, problem='')


@admin.register(QuestionReport)
class QuestionReportAdmin(admin.ModelAdmin):
    list_display = ('question', 'note', 'school', 'resolved', 'created_at')
    list_filter = ('resolved',)
    raw_id_fields = ('question', 'user')
