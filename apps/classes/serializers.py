from django.db import transaction
from rest_framework import serializers

from .models import Class, Level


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
