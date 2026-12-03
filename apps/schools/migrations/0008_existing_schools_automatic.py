from datetime import date

from django.db import migrations

TERMS = ['1st Term', '2nd Term', '3rd Term']


def _index(session, term):
    return int(str(session)[:4]) * 3 + TERMS.index(term)


def _today_index(today):
    start = today.year if today.month >= 8 else today.year - 1
    term = 0 if today.month >= 8 else 1 if today.month <= 4 else 2
    return start * 3 + term


def switch_on(apps, schema_editor):
    """Every existing school follows the date. One already within a term of it keeps its term and its small shift,
    so nothing jumps on the day this runs. One that has fallen further behind is moved to the date, and the
    dashboard tells its admin."""
    School = apps.get_model('schools', 'School')
    today = date.today()
    now = _today_index(today)
    for school in School.objects.filter(session_auto=False):
        try:
            gap = _index(school.current_academic_year, school.current_term) - now
        except (ValueError, IndexError):
            gap = None                                      # an unreadable value is treated as out of date
        school.session_auto = True
        if gap is not None and -1 <= gap <= 1:
            school.session_offset = gap
            school.save(update_fields=['session_auto', 'session_offset'])
        else:
            start, i = divmod(now, 3)
            school.session_offset = 0
            school.current_academic_year, school.current_term = f'{start}/{start + 1}', TERMS[i]
            school.session_changed_on = today
            school.save(update_fields=['session_auto', 'session_offset', 'current_academic_year',
                                       'current_term', 'session_changed_on'])


class Migration(migrations.Migration):

    dependencies = [
        ('schools', '0007_school_session_auto'),
    ]

    operations = [
        migrations.RunPython(switch_on, migrations.RunPython.noop),
    ]
