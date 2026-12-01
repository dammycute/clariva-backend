"""Staff import: check the whole file first, then save every row or none."""
from django.core.cache import cache
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.schools.models import School
from apps.staff.models import TeacherProfile

URL = '/api/staff/import_csv/'
HEAD = 'first_name,last_name,email,role,date_joined\n'
GOOD = HEAD + 'Ada,Obi,ada@imp.test,Teacher,2025-01-15\nBola,Ade,bola@imp.test,Bursar,\n'


class StaffImportTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Imp', subdomain='staff-imp', status='active')
        self.admin = User.objects.create_user(
            username='boss', email='boss@imp.test', password='Long-enough-1', role='school_admin',
            school=self.school)
        self.client.force_authenticate(self.admin)

    def _send(self, csv, **extra):
        return self.client.post(URL, {'csv': csv, **extra}, format='json')

    def _people(self):
        return User.objects.exclude(pk=self.admin.pk)

    def test_a_check_lists_who_would_be_made_and_saves_nothing(self):
        reply = self._send(GOOD, check_only=True)
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual([(r['name'], r['email'], r['role']) for r in reply.data['ready']],
                         [('Ada Obi', 'ada@imp.test', 'Teacher'), ('Bola Ade', 'bola@imp.test', 'Bursary')])
        self.assertEqual((reply.data['created'], reply.data['errors']), (0, []))
        self.assertFalse(self._people().exists())

    def test_one_bad_row_saves_nothing_and_every_bad_row_is_named(self):
        csv = GOOD + ',NoName,x@imp.test,Teacher,\nCee,Dee,not-an-email,Teacher,\nEee,Eff,ada@imp.test,Teacher,\n' \
                     'Gee,Aitch,boss@imp.test,Teacher,\nJay,Kay,jay@imp.test,Wizard,\n'
        reply = self._send(csv)
        self.assertEqual(reply.data['created'], 0, reply.data)
        self.assertEqual([e.split(':')[0] for e in reply.data['errors']],
                         ['Row 4', 'Row 5', 'Row 6', 'Row 7', 'Row 8'])
        self.assertEqual(reply.data['credentials'], [])
        self.assertFalse(self._people().exists())

    def test_a_good_file_makes_everyone_and_sending_it_again_makes_no_copies(self):
        reply = self._send(GOOD)
        self.assertEqual(reply.data['created'], 2, reply.data)
        self.assertEqual(len(reply.data['credentials']), 2)
        self.assertTrue(all(u.must_change_password for u in self._people()))
        again = self._send(GOOD)
        self.assertEqual(again.data['created'], 0)
        self.assertEqual(len(again.data['errors']), 2)
        self.assertEqual(self._people().count(), 2)

    def test_a_failure_while_saving_leaves_nobody_half_made(self):
        from unittest.mock import patch
        with patch.object(TeacherProfile.objects, 'create', side_effect=RuntimeError('disk full')):
            reply = self._send(HEAD + 'Bola,Ade,bola@imp.test,Bursar,\nAda,Obi,ada@imp.test,Teacher,\n')
        self.assertEqual(reply.status_code, 500)
        self.assertNotIn('disk full', str(reply.data))
        self.assertFalse(self._people().exists())

    def test_a_date_that_cannot_be_read_is_a_warning(self):
        reply = self._send(HEAD + 'Ada,Obi,ada@imp.test,Teacher,sometime\n', check_only=True)
        self.assertEqual(reply.data['errors'], [])
        self.assertIn('Row 2', reply.data['warnings'][0])

    def test_odd_files_are_refused(self):
        for csv in ('', 'name,mail\nA,b\n', HEAD, HEAD + 'A,B,c@imp.test,,\n' * 501):
            reply = self._send(csv)
            self.assertEqual(reply.data['created'], 0, csv[:40])
            self.assertTrue(reply.data['errors'], csv[:40])
        self.assertEqual(self._send(None).status_code, 200)
        self.assertFalse(self._people().exists())
