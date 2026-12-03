from django.db import migrations

OLD_DOMAINS = ('clarriva.com', 'clariva.ng')


def blank_made_up_emails(apps, schema_editor):
    """Students and parents were given an address made from their login (<login>@<school>.<domain>). It can
    not receive mail, so it is cleared; they sign in with the admission number and can add a real email later.
    Only family accounts whose address is on their own school's made-up domain are touched, and an address that
    was confirmed by a code is never cleared."""
    User = apps.get_model('accounts', 'User')
    School = apps.get_model('schools', 'School')
    for school_id, subdomain in School.objects.values_list('id', 'subdomain'):
        for domain in OLD_DOMAINS:
            User.objects.filter(
                school_id=school_id, role__in=('student', 'parent'), email_verified_at__isnull=True,
                email__iendswith='@%s.%s' % (subdomain, domain),
            ).update(email='')
    User.objects.filter(role='parent', email_verified_at__isnull=True, email__iendswith='@parent.clariva.ng').update(email='')


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0013_user_unique_verified_phone'),
        ('schools', '0006_school_message_settings'),
    ]

    operations = [
        # Going back cannot rebuild what was cleared, and nothing needs it.
        migrations.RunPython(blank_made_up_emails, migrations.RunPython.noop),
    ]
