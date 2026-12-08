"""A tutorial centre's own questions (TUTORIAL_CENTRES_PLAN.md, section 5).

Tutors add questions that only their centre sees. Once published they sit in practice and in the
exam bank picker next to the shared past questions. Answers are in this API, so students get nothing here.
"""
from django.db.models import Q
from rest_framework import serializers, viewsets

from apps.mixins import SchoolFilterMixin
from apps.permissions import STAFF_WRITE_ROLES

from .models import LETTERS, BankQuestion
from .views import TutorOnly


class OwnQuestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankQuestion
        fields = ('id', 'exam', 'subject', 'year', 'number', 'topic', 'text', 'passage', 'options', 'answer',
                  'explanation', 'status', 'created_at', 'updated_at')
        read_only_fields = ('id', 'created_at', 'updated_at')
        validators = []          # the unique check is done below, with a clear message

    def validate_subject(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('Enter the subject.')
        return value

    def validate_text(self, value):
        if not value.strip():
            raise serializers.ValidationError('Enter the question.')
        return value.strip()

    def validate_options(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('Options must be letters with their text.')
        options = {}
        for letter in LETTERS:
            text = value.get(letter)
            if text is not None and not isinstance(text, str):
                raise serializers.ValidationError('Each option must be text.')
            if text and text.strip():
                options[letter] = text.strip()
        if set(value) - set(LETTERS):
            raise serializers.ValidationError('Options can only be A to E.')
        if len(options) < 2:
            raise serializers.ValidationError('Give at least two options.')
        if list(options) != list(LETTERS[:len(options)]):
            raise serializers.ValidationError('Fill the options in order, starting from A.')
        return options

    def validate(self, attrs):
        get = lambda name: attrs.get(name, getattr(self.instance, name, None))  # noqa: E731
        options, answer = get('options') or {}, (get('answer') or '').upper()
        if answer not in options:
            raise serializers.ValidationError({'answer': 'Pick the right answer from the options.'})
        if 'answer' in attrs:
            attrs['answer'] = answer
        year, number = get('year'), get('number')
        if year and number:
            clash = BankQuestion.objects.filter(school_id=self.context['request'].user.school_id,
                                                exam=get('exam'), subject=get('subject'), year=year, number=number)
            if self.instance:
                clash = clash.exclude(pk=self.instance.pk)
            if clash.exists():
                raise serializers.ValidationError({'number': f'Your centre already has question {number} '
                                                             f'of {year} for this subject.'})
        return attrs


class OwnQuestionViewSet(SchoolFilterMixin, viewsets.ModelViewSet):
    """`?exam=` `?subject=` `?status=` `?search=` filter the list."""
    queryset = BankQuestion.objects.all()
    serializer_class = OwnQuestionSerializer
    permission_classes = SchoolFilterMixin.permission_classes + (TutorOnly,)
    read_roles = STAFF_WRITE_ROLES
    write_roles = STAFF_WRITE_ROLES

    def get_queryset(self):
        qs = super().get_queryset().order_by('-created_at')
        params = self.request.query_params
        for name in ('exam', 'subject', 'status'):
            if params.get(name):
                qs = qs.filter(**{name: params[name]})
        if params.get('search'):
            term = params['search']
            qs = qs.filter(Q(text__icontains=term) | Q(topic__icontains=term))
        return qs
