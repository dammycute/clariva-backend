"""Count records that point at another school's records. It never changes anything.

    venv\\Scripts\\python manage.py report_cross_school_links
"""
from django.apps import apps
from django.core.management.base import BaseCommand
from django.db.models import F


def _has_school(model):
    return any(f.attname == 'school_id' for f in model._meta.concrete_fields)


def _path_to_school(model):
    """How a row of this model reaches its school, or None for rows that belong to no school."""
    if _has_school(model):
        return 'school_id'
    for field in model._meta.concrete_fields:
        if field.many_to_one and _has_school(field.related_model):
            return f'{field.name}__school_id'
    return None


class Command(BaseCommand):
    help = 'Count links that cross two schools. Reads only.'

    def handle(self, *args, **options):
        found = 0
        for model in apps.get_models(include_auto_created=True):
            own = _path_to_school(model)
            if own is None:
                continue
            for field in model._meta.concrete_fields:
                if not (field.is_relation and field.many_to_one) or field.name == 'school':
                    continue
                if not _has_school(field.related_model):
                    continue
                path = f'{field.name}__school_id'
                if path == own:
                    continue
                wrong = (model._default_manager
                         .filter(**{f'{field.name}__isnull': False, f'{own}__isnull': False})
                         .exclude(**{path: F(own)}).count())
                if wrong:
                    found += wrong
                    self.stdout.write(f'{model._meta.label}.{field.name}: {wrong}')
        if found:
            self.stdout.write(f'{found} link(s) point at another school. Nothing was changed.')
        else:
            self.stdout.write('No record points at another school.')
