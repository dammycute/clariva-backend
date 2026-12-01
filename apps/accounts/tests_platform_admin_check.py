"""The owner's check command for planted platform admins.

A pasted restore file could create a ``super_admin`` with no password. The command
must find it, print only what is needed, and change nothing.
"""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.accounts.models import User


def run_command():
    out = StringIO()
    call_command('list_platform_admins_without_password', stdout=out)
    return out.getvalue()


class PlatformAdminCheckTests(TestCase):

    def test_says_none_when_every_platform_admin_can_sign_in(self):
        User.objects.create_user(username='boss', email='boss@x.test', password='pw-123456-ok',
                                 role='super_admin')
        self.assertIn('No platform admin', run_command())

    def test_lists_a_platform_admin_with_no_password(self):
        User.objects.create(username='planted', email='planted@x.test', role='super_admin',
                            is_active=True)                    # password stays ''
        output = run_command()
        self.assertIn('planted@x.test', output)
        self.assertIn('1 platform admin', output)

    def test_lists_a_platform_admin_with_an_unusable_password(self):
        user = User.objects.create_user(username='locked', email='locked@x.test',
                                        password='pw-123456-ok', role='super_admin')
        user.set_unusable_password()
        user.save(update_fields=['password'])
        self.assertIn('locked@x.test', run_command())

    def test_ignores_other_roles(self):
        User.objects.create(username='pupil', email='pupil@x.test', role='student')
        self.assertIn('No platform admin', run_command())

    def test_it_changes_nothing(self):
        User.objects.create(username='planted', email='planted@x.test', role='super_admin')
        before = list(User.objects.order_by('id').values_list('id', 'password', 'is_active'))
        run_command()
        after = list(User.objects.order_by('id').values_list('id', 'password', 'is_active'))
        self.assertEqual(before, after)

    def test_it_does_not_print_a_password_hash(self):
        user = User.objects.create_user(username='boss', email='boss@x.test',
                                        password='pw-123456-ok', role='super_admin')
        user.set_unusable_password()
        user.save(update_fields=['password'])
        self.assertNotIn(user.password, run_command())
