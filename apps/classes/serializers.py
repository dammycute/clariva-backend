from django.db import transaction
from rest_framework import serializers

from .models import Class, Level, SubjectGroup, TeachingAssignment


def level_in_use(school_id, name):
    """True when a class or fee item of the school is stored under this level name.

    Subjects do not count: every school gets starter subjects for each level, and they follow
    a rename (see LevelSerializer.update).
    """
    from apps.fees.models import FeeItem
    if Class.objects.filter(school_id=school_id, year_group__iexact=name).exists():
        return True
    for item in FeeItem.objects.filter(school_id=school_id):
        if (item.year_group or '').lower() == name.lower():
            return True
        if any(str(key).lower() == name.lower() for key in (item.pricing_tiers or {})):
            return True
    return False


class ClassSerializer(serializers.ModelSerializer):
    form_teacher_name = serializers.SerializerMethodField()

    class Meta:
        model = Class
        fields = '__all__'
        read_only_fields = ('school',)

    def get_form_teacher_name(self, obj):
        if obj.form_teacher:
            return obj.form_teacher.get_full_name()
        return None


class LevelSerializer(serializers.ModelSerializer):
    next_level_name = serializers.SerializerMethodField()
    in_use = serializers.SerializerMethodField()

    class Meta:
        model = Level
        fields = ('id', 'school', 'section', 'name', 'order', 'next_level', 'next_level_name',
                  'is_active', 'in_use')
        read_only_fields = ('school',)
        extra_kwargs = {'order': {'required': False}}
        validators = []                     # the name rule below is not case sensitive

    def get_next_level_name(self, obj):
        return obj.next_level.name if obj.next_level_id else None

    def get_in_use(self, obj):
        return level_in_use(obj.school_id, obj.name)

    def validate_name(self, value):
        name = ' '.join(str(value or '').split())
        if not name:
            raise serializers.ValidationError('Write a name for the level.')
        school_id = (self.instance.school_id if self.instance
                     else self.context['request'].user.school_id)
        clash = Level.objects.filter(school_id=school_id, name__iexact=name)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError('You already have a level with that name.')
        if (self.instance is not None and name != self.instance.name
                and level_in_use(school_id, self.instance.name)):
            raise serializers.ValidationError(
                f'{self.instance.name} has classes or fees. Move them first, then rename it.')
        if self.instance is not None and name != self.instance.name:
            from apps.exams.models import Subject
            if Subject.objects.filter(school_id=school_id, year_group__iexact=name).exists():
                raise serializers.ValidationError(f'There are already subjects saved under {name}.')
        return name

    def update(self, instance, validated_data):
        from apps.exams.models import Subject
        old = instance.name
        with transaction.atomic():
            level = super().update(instance, validated_data)
            if level.name != old:
                Subject.objects.filter(school_id=level.school_id, year_group=old).update(year_group=level.name)
        return level


class TeachingAssignmentSerializer(serializers.ModelSerializer):
    teacher_name = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()
    class_name = serializers.SerializerMethodField()

    class Meta:
        model = TeachingAssignment
        fields = ('id', 'school', 'teacher', 'teacher_name', 'subject', 'subject_name',
                  'class_group', 'class_name')
        read_only_fields = ('school',)
        validators = []                    # the duplicate rule is answered below, in plain words

    def get_teacher_name(self, obj):
        return obj.teacher.get_full_name()

    def get_subject_name(self, obj):
        return obj.subject.name

    def get_class_name(self, obj):
        return obj.class_group.name

    def validate(self, attrs):
        subject = attrs.get('subject') or getattr(self.instance, 'subject', None)
        class_group = attrs.get('class_group') or getattr(self.instance, 'class_group', None)
        if subject is not None and class_group is not None:
            if (subject.year_group or '').lower() != (class_group.year_group or '').lower():
                raise serializers.ValidationError(
                    f'{subject.name} is a {subject.year_group} subject, but {class_group.name} is a '
                    f'{class_group.year_group} class. Choose a class of the same year group.')
        teacher = attrs.get('teacher') or getattr(self.instance, 'teacher', None)
        if teacher is not None and subject is not None and class_group is not None:
            same = TeachingAssignment.objects.filter(teacher=teacher, subject=subject, class_group=class_group)
            if self.instance is not None:
                same = same.exclude(pk=self.instance.pk)
            if same.exists():
                raise serializers.ValidationError('That teacher already has this class for this subject.')
        return attrs


class SubjectGroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubjectGroup
        fields = ('id', 'school', 'name', 'year_group', 'subjects')
        read_only_fields = ('school',)
        validators = []

    def validate(self, attrs):
        year_group = (attrs.get('year_group') or getattr(self.instance, 'year_group', '') or '').strip()
        subjects = attrs.get('subjects')
        if subjects is not None:
            wrong = [s.name for s in subjects if (s.year_group or '').lower() != year_group.lower()]
            if wrong:
                raise serializers.ValidationError(
                    {'subjects': f'These are not {year_group} subjects: {", ".join(wrong)}.'})
        name = (attrs.get('name') or getattr(self.instance, 'name', '') or '').strip()
        school_id = (self.instance.school_id if self.instance else self.context['request'].user.school_id)
        same = SubjectGroup.objects.filter(school_id=school_id, year_group__iexact=year_group, name__iexact=name)
        if self.instance is not None:
            same = same.exclude(pk=self.instance.pk)
        if same.exists():
            raise serializers.ValidationError({'name': f'You already have a group called {name} for {year_group}.'})
        return attrs
