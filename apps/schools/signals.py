from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import School

NERDC_SUBJECTS = {
    'JSS1': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Basic Science', 'BSC'),
        ('Basic Technology', 'BKT'), ('Social Studies', 'SOS'), ('Civic Education', 'CVE'),
        ('Business Studies', 'BUS'), ('Agricultural Science', 'AGR'), ('Home Economics', 'HEC'),
        ('Computer Studies', 'CSC'), ('Physical & Health Education', 'PHE'),
        ('French', 'FRN'), ('Christian Religious Studies', 'CRS'),
        ('Creative Arts', 'CRA'), ('Music', 'MUS'),
    ],
    'JSS2': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Basic Science', 'BSC'),
        ('Basic Technology', 'BKT'), ('Social Studies', 'SOS'), ('Civic Education', 'CVE'),
        ('Business Studies', 'BUS'), ('Agricultural Science', 'AGR'), ('Home Economics', 'HEC'),
        ('Computer Studies', 'CSC'), ('Physical & Health Education', 'PHE'),
        ('French', 'FRN'), ('Christian Religious Studies', 'CRS'),
        ('Creative Arts', 'CRA'), ('Music', 'MUS'),
    ],
    'JSS3': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Basic Science', 'BSC'),
        ('Basic Technology', 'BKT'), ('Social Studies', 'SOS'), ('Civic Education', 'CVE'),
        ('Business Studies', 'BUS'), ('Agricultural Science', 'AGR'), ('Home Economics', 'HEC'),
        ('Computer Studies', 'CSC'), ('Physical & Health Education', 'PHE'),
        ('French', 'FRN'), ('Christian Religious Studies', 'CRS'),
        ('Creative Arts', 'CRA'), ('Music', 'MUS'),
    ],
    'SS1': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Biology', 'BIO'),
        ('Chemistry', 'CHM'), ('Physics', 'PHY'), ('Further Mathematics', 'FUR'),
        ('Geography', 'GEO'), ('Government', 'GOV'), ('Economics', 'ECO'),
        ('Commerce', 'COM'), ('Accounting', 'ACC'), ('Literature in English', 'LIT'),
        ('Agricultural Science', 'AGR'), ('Computer Studies', 'CSC'),
        ('Civic Education', 'CVE'), ('Physical & Health Education', 'PHE'),
        ('Christian Religious Studies', 'CRS'), ('History', 'HIS'),
    ],
    'SS2': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Biology', 'BIO'),
        ('Chemistry', 'CHM'), ('Physics', 'PHY'), ('Further Mathematics', 'FUR'),
        ('Geography', 'GEO'), ('Government', 'GOV'), ('Economics', 'ECO'),
        ('Commerce', 'COM'), ('Accounting', 'ACC'), ('Literature in English', 'LIT'),
        ('Agricultural Science', 'AGR'), ('Computer Studies', 'CSC'),
        ('Civic Education', 'CVE'), ('Physical & Health Education', 'PHE'),
        ('Christian Religious Studies', 'CRS'), ('History', 'HIS'),
    ],
    'SS3': [
        ('English', 'ENG'), ('Mathematics', 'MTH'), ('Biology', 'BIO'),
        ('Chemistry', 'CHM'), ('Physics', 'PHY'), ('Further Mathematics', 'FUR'),
        ('Geography', 'GEO'), ('Government', 'GOV'), ('Economics', 'ECO'),
        ('Commerce', 'COM'), ('Accounting', 'ACC'), ('Literature in English', 'LIT'),
        ('Agricultural Science', 'AGR'), ('Computer Studies', 'CSC'),
        ('Civic Education', 'CVE'), ('Physical & Health Education', 'PHE'),
        ('Christian Religious Studies', 'CRS'), ('History', 'HIS'),
    ],
}


# Starter subjects for primary levels. A school or an education adviser should check them.
# Early years has none: nursery pupils get comment reports later, not subject marks.
PRIMARY_SUBJECT_LIST = [
    ('English Studies', 'ENG'), ('Mathematics', 'MTH'), ('Basic Science and Technology', 'BST'),
    ('Social Studies', 'SOS'), ('Civic Education', 'CVE'), ('Christian Religious Studies', 'CRS'),
    ('Cultural and Creative Arts', 'CCA'), ('Physical and Health Education', 'PHE'),
    ('Computer Studies', 'CSC'),
]
STARTER_SUBJECTS = {
    **NERDC_SUBJECTS,
    **{f'Primary {n}': PRIMARY_SUBJECT_LIST for n in range(1, 7)},
}


def create_default_subjects(school, year_groups=None):
    """Starter subjects for the given year groups (default: every level the school has switched on).

    Safe to run again: a subject that already exists under that name is left alone.
    """
    from apps.exams.models import Subject
    from apps.classes.models import Level
    if year_groups is None:
        year_groups = list(Level.objects.filter(school=school, is_active=True).values_list('name', flat=True))
    have = set(Subject.objects.filter(school=school).values_list('name', 'year_group'))
    # One insert for the whole list. These are manual-grading subjects, so no draft exams follow from them.
    new = [Subject(school=school, name=name, code=code, year_group=year_group, is_core=True)
           for year_group in year_groups for name, code in STARTER_SUBJECTS.get(year_group, [])
           if (name, year_group) not in have]
    Subject.objects.bulk_create(new, ignore_conflicts=True)
    return len(new)


@receiver(post_save, sender=School)
def school_post_save(sender, instance, created, **kwargs):
    if created:
        from apps.classes.levels import create_default_levels
        create_default_levels(instance)
        create_default_subjects(instance)
