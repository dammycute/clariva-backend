"""Give every school that already exists its levels. Nothing is renamed or deleted.

Existing schools get JSS1-3 and SS1-3 switched on (what they use today), the early years and
primary levels switched off, and any other year group they already typed on a class, subject or
fee item kept as a level. The template is copied here on purpose: a migration must not change
when the app's code changes.
"""
from django.db import migrations

TEMPLATE = [
    ('early_years', ['Creche', 'Nursery 1', 'Nursery 2', 'Kindergarten']),
    ('primary', [f'Primary {n}' for n in range(1, 7)]),
    ('junior_secondary', ['JSS1', 'JSS2', 'JSS3']),
    ('senior_secondary', ['SS1', 'SS2', 'SS3']),
]
ON = {'junior_secondary', 'senior_secondary'}


def fill(apps, schema_editor):
    School = apps.get_model('schools', 'School')
    Level = apps.get_model('classes', 'Level')
    Class = apps.get_model('classes', 'Class')
    Subject = apps.get_model('exams', 'Subject')
    FeeItem = apps.get_model('fees', 'FeeItem')
    for school in School.objects.all():
        existing = {l.name.lower(): l for l in Level.objects.filter(school=school)}
        chain, order = [], 0
        for section, names in TEMPLATE:
            for name in names:
                order += 10
                level = existing.get(name.lower())
                if level is None:
                    level = Level.objects.create(school=school, section=section, name=name,
                                                 order=order, is_active=section in ON)
                    existing[name.lower()] = level
                chain.append(level)
        for current, following in zip(chain, chain[1:]):
            if current.next_level_id is None:
                current.next_level = following
                current.save(update_fields=['next_level'])
        used = set()
        for model in (Class, Subject, FeeItem):
            used.update(v.strip() for v in
                        model.objects.filter(school=school).values_list('year_group', flat=True)
                        if v and v.strip())
        last = max([l.order for l in existing.values()] or [0])
        for name in sorted(used, key=str.lower):
            if name.lower() not in existing:
                last += 10
                existing[name.lower()] = Level.objects.create(
                    school=school, section='junior_secondary', name=name[:20], order=last,
                    is_active=True)


class Migration(migrations.Migration):

    dependencies = [
        ('classes', '0002_level'),
        ('exams', '0001_initial'),
        ('fees', '0001_initial'),
    ]

    operations = [
        # Going back leaves the levels in place: the table is removed by 0002 itself.
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
